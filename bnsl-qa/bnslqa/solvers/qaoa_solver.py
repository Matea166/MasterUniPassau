import hashlib
import json
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from time import perf_counter, time_ns

import numpy as np

from .solver_utils import InvalidSampleError, sample_violations


def adjacency_from_bits(bits, indices, n):
    """Decode selected edge variables using row=parent, column=child."""
    if bits is None:
        return None
    adjacency = np.zeros((n, n), dtype=int)
    for (kind, parent, child), bit in zip(indices, bits):
        if kind == "d":
            adjacency[parent, child] = bit
    return adjacency.tolist()


def ising_coefficients(Q):
    Q = np.asarray(Q, dtype=float)
    if Q.ndim != 2 or Q.shape[0] != Q.shape[1] or not Q.size or not np.isfinite(Q).all():
        raise ValueError("Q must be a nonempty, finite square matrix.")
    pairs = np.triu(Q + Q.T, 1) / 4
    linear = -np.diag(Q) / 2 - pairs.sum(axis=0) - pairs.sum(axis=1)
    offset = np.trace(Q) / 2 + pairs.sum()
    return linear, pairs, float(offset)


def build_circuit(Q, reps=1):
    from qiskit.circuit.library import qaoa_ansatz
    from qiskit.quantum_info import SparsePauliOp

    linear, pairs, offset = ising_coefficients(Q)
    scale = float(max(np.max(np.abs(linear)), np.max(np.abs(pairs)))) or 1.0
    terms = [("Z", [i], coefficient / scale) for i, coefficient in enumerate(linear) if coefficient]
    terms += [("ZZ", [int(i), int(j)], pairs[i, j] / scale) for i, j in zip(*np.nonzero(pairs))]
    operator = SparsePauliOp.from_sparse_list(terms or [("Z", [0], 0.0)], num_qubits=len(linear))
    circuit = qaoa_ansatz(operator, reps=reps)
    parameters = list(circuit.parameters)
    angles = parameters[reps:] + parameters[:reps]
    circuit.measure_all()
    return circuit, angles, scale, offset


def sample_bits(bitstring, width):
    bits = bitstring.replace(" ", "")
    if len(bits) != width or set(bits) - {"0", "1"}:
        raise ValueError("Measured bitstring does not match the QUBO width.")
    return np.array([int(bit) for bit in bits[::-1]], dtype=int)


def write_result(path, result):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(result, indent=2) + "\n")
    temporary.replace(path)


def select_ibm_backend(min_num_qubits, backend_name="auto", api_key_file=None, instance=None):
    from qiskit_ibm_runtime import QiskitRuntimeService

    account = {"instance": instance} if instance else {}
    if api_key_file:
        token = Path(api_key_file).read_text().strip()
        if not token:
            raise ValueError("The IBM API key file is empty.")
        account.update(channel="ibm_quantum_platform", token=token)
    service = QiskitRuntimeService(**account)
    if backend_name == "auto":
        backend = service.least_busy(operational=True, simulator=False,
                                     min_num_qubits=min_num_qubits)
    else:
        backend = service.backend(backend_name)
    if min_num_qubits > backend.num_qubits:
        raise ValueError("The selected IBM backend has too few qubits.")
    return backend


def compile_ibm(circuit, backend, seed):
    from qiskit.transpiler.preset_passmanagers import generate_preset_pass_manager

    if circuit.num_qubits > backend.num_qubits:
        raise ValueError("The selected IBM backend has too few qubits.")
    pm = generate_preset_pass_manager(backend=backend, optimization_level=1,
                                      seed_transpiler=seed)
    isa_qc = pm.run(circuit)
    metadata = {"backend": backend.name,
                "compiled_qubits": isa_qc.num_qubits, "depth": isa_qc.depth(),
                "two_qubit_gates": sum(item.operation.num_qubits == 2 for item in isa_qc.data)}
    return isa_qc, metadata


def prepare_ibm(circuit, backend_name, seed, api_key_file=None, instance=None):
    from qiskit_ibm_runtime import SamplerV2

    backend = select_ibm_backend(circuit.num_qubits, backend_name, api_key_file, instance)
    isa_qc, metadata = compile_ibm(circuit, backend, seed)
    return isa_qc, SamplerV2(mode=backend), metadata


def sample_ibm(circuit, sampler, shots, backend_info, on_submit=None):
    job = sampler.run([circuit], shots=shots)
    metadata = dict(backend_info, job_id=job.job_id(), shots=shots)
    if on_submit:
        on_submit(metadata)
    result = job.result()
    counts = result[0].data.meas.get_counts()

    # Timing is optional: a metrics failure should not discard the counts.
    try:
        timestamps = job.metrics().get("timestamps") or {}
        metadata["timestamps"] = {key: str(timestamps[key]) for key in
                                  ("created", "running", "finished") if timestamps.get(key)}
        if timestamps.get("created") and timestamps.get("finished"):
            created = datetime.fromisoformat(str(timestamps["created"]).replace("Z", "+00:00"))
            finished = datetime.fromisoformat(str(timestamps["finished"]).replace("Z", "+00:00"))
            metadata["elapsed_seconds"] = (finished - created).total_seconds()
    except (TypeError, ValueError):
        metadata["timestamps_status"] = "invalid"
    except Exception:
        metadata["metrics_status"] = "unavailable"
    try:
        qpu_time = job.usage()
        if isinstance(qpu_time, (int, float)):
            metadata["qpu_seconds"] = qpu_time
            print(f"QPU usage time: {qpu_time:.4f} s")
    except Exception:
        metadata["usage_status"] = "unavailable"
    if "elapsed_seconds" in metadata:
        print(f"Total job time: {metadata['elapsed_seconds']:.4f} s")
    return counts, metadata


def solve(Q, reps=1, shots=1024, maxiter=30, seed=42,
          sample_validator=None, ibm_backend=None, on_submit=None, final_shots=None,
          ibm_api_key_file=None, ibm_instance=None, ibm_execution=None, on_checkpoint=None):
    from scipy.optimize import minimize

    Q = np.asarray(Q, dtype=float)
    final_shots = shots if final_shots is None else final_shots
    maxiter = 30 if maxiter is None else maxiter
    if min(reps, shots, final_shots) < 1:
        raise ValueError("Repetitions and shots must be positive.")
    if maxiter < 2 * reps + 2:
        raise ValueError("COBYLA needs at least 2 * reps + 2 evaluations.")
    if ibm_execution is not None:
        if not ibm_backend:
            raise ValueError("A prepared IBM execution requires IBM hardware mode.")
        compiled, angles, scale, offset, sampler, backend_info = ibm_execution
        if compiled.num_clbits != len(Q) or len(angles) != 2 * reps:
            raise ValueError("Prepared circuit does not match QUBO width or QAOA depth.")
    else:
        circuit, angles, scale, offset = build_circuit(Q, reps)
    noise_settings = None if ibm_backend else {"model": "none"}
    training = "IBM QPU sampling" if ibm_backend else "ideal Aer simulation"
    started = perf_counter()
    if ibm_backend and ibm_execution is None:
        compiled, sampler, backend_info = prepare_ibm(
            circuit, ibm_backend, seed, api_key_file=ibm_api_key_file, instance=ibm_instance)
    elif not ibm_backend:
        # Aer is an explicit local testing mode; IBM execution never enters here.
        from qiskit import transpile
        from qiskit_aer import AerSimulator
        from qiskit_aer.primitives import SamplerV2

        backend_options = {"method": "statevector"}
        simulator = AerSimulator(**backend_options)
        compiled = transpile(circuit, simulator, optimization_level=1, seed_transpiler=seed)
        sampler = SamplerV2(default_shots=shots, seed=seed,
                            options={"backend_options": backend_options})
        backend_info = {"backend": "aer_simulator_statevector", "depth": compiled.depth(),
                        "two_qubit_gates": sum(item.operation.num_qubits == 2 for item in compiled.data)}
    history = []
    jobs = []
    best = {"value": float("inf"), "angles": None}
    fraction = (np.arange(reps) + 0.5) / reps
    initial = np.concatenate([fraction, -(1 - fraction)])

    def progress(values):
        return {"execution": jobs[-1], "jobs": jobs, "angles": values.tolist(),
                "parameter_order": [parameter.name for parameter in angles],
                "initialization": "linear_ramp", "initial_angles": initial.tolist(),
                "seed": seed, "reps": reps, "shots_per_evaluation": shots,
                "max_evaluations": maxiter, "max_ibm_jobs": maxiter + 1,
                "training_shots": shots * len(history), "final_shots": final_shots,
                "history": history, "parameter_training": training, "aer_noise": noise_settings}

    def measure(values, shot_count, phase):
        bound = compiled.assign_parameters(dict(zip(angles, values)))
        if not ibm_backend:
            return sampler.run([bound], shots=shot_count).result()[0].data.meas.get_counts()
        evaluation = len(history) + 1 if phase == "training" else None

        def submitted(metadata):
            jobs.append(dict(metadata, phase=phase, evaluation=evaluation, status="submitted"))
            if on_submit:
                on_submit(progress(values))

        counts, metadata = sample_ibm(bound, sampler, shot_count, backend_info, submitted)
        jobs[-1].update(metadata, status="completed")
        return counts

    def objective(values):
        counts = measure(values, shots, "training")
        energy = sum(count * float((bits := sample_bits(key, len(Q))) @ Q @ bits)
                     for key, count in counts.items()) / sum(counts.values())
        history.append({"mean_energy": energy, "angles": values.tolist(), "counts": counts,
                        **({"job_id": jobs[-1]["job_id"]} if ibm_backend else {})})
        if energy < best["value"]:
            best.update(value=energy, angles=values.copy())
        if ibm_backend and on_checkpoint:
            on_checkpoint(progress(values))
        return (energy - offset) / scale

    optimization = minimize(objective, initial, method="COBYLA", options={"maxiter": maxiter})
    training_seconds = perf_counter() - started
    counts = measure(best["angles"], final_shots, "final")
    if ibm_backend and on_checkpoint:
        on_checkpoint(dict(progress(best["angles"]), counts=counts))
    execution = dict(jobs[-1]) if ibm_backend else backend_info
    candidates = []
    for bitstring, count in counts.items():
        bits = sample_bits(bitstring, len(Q))
        candidates.append((float(bits @ Q @ bits), -count, bitstring, bits.tolist()))
    selected = min(candidates) if candidates else None
    violations = sample_validator(selected[3]) if selected is not None and sample_validator else []
    rejected = selected if violations else None
    if violations:
        selected = None
    packages = ["qiskit", "numpy", "scipy",
                "qiskit-ibm-runtime" if ibm_backend else "qiskit-aer"]
    return {"status": "completed" if selected else "no_valid_graph", "method": "QAOA",
            "parameter_training": training, "aer_noise": noise_settings, "execution": execution,
            "jobs": jobs, "max_ibm_jobs": maxiter + 1 if ibm_backend else 0,
            "qpu_seconds": sum(job.get("qpu_seconds", 0) for job in jobs)
                           if any("qpu_seconds" in job for job in jobs) else None,
            "qubits": len(Q), "reps": reps, "shots_per_evaluation": shots,
            "training_shots": shots * len(history), "final_shots": sum(counts.values()),
            "seed": seed, "max_evaluations": maxiter,
            "optimizer": "COBYLA", "initialization": "linear_ramp", "initial_angles": initial.tolist(),
            "optimizer_success": bool(optimization.success),
            "optimizer_message": str(optimization.message), "evaluations": len(history),
            "angles": best["angles"].tolist(), "parameter_order": [parameter.name for parameter in angles],
            "training_mean_energy": best["value"],
            "ising_scale": scale, "ising_offset": offset, "history": history,
            "counts": counts, "best_bits": selected[3] if selected else None,
            "best_energy": selected[0] if selected else None,
            "constraint_violations": violations,
            "rejected_bits": rejected[3] if rejected else None,
            "rejected_energy": rejected[0] if rejected else None,
            "training_seconds": training_seconds, "total_seconds": perf_counter() - started,
            "versions": {package: version(package) for package in packages}}


def main(args):
    from .qubo_matrix import calcQUBOMatrix
    from .solver_utils import getData, printAdjMat
    import torch

    examples, n, states, name, _ = getData(args.dataset)
    width = n * (n - 1) + 2 * n + n * (n - 1) // 2
    ibm = args.qaoa_backend == "ibm"
    maxiter = getattr(args, "maxiter", None)
    maxiter = 30 if maxiter is None else maxiter
    if min(args.reps, args.shots, args.shots if args.final_shots is None else args.final_shots) < 1:
        raise ValueError("Repetitions and shots must be positive.")
    if maxiter < 2 * args.reps + 2:
        raise ValueError("COBYLA needs at least 2 * reps + 2 evaluations.")
    noise_settings = None if ibm else {"model": "none"}
    plan = {"dataset": name, "attributes": n, "qubits": width,
            "statevector_gib": None if ibm else 16 * 2 ** width / 1024 ** 3,
            "reps": args.reps, "max_evaluations": maxiter,
            "max_ibm_jobs": maxiter + 1 if ibm else 0,
            "shots_per_evaluation": args.shots,
            "final_shots": args.shots if args.final_shots is None else args.final_shots,
            "parameter_training": "IBM QPU sampling" if ibm else "ideal Aer simulation",
            "aer_noise": noise_settings, "backend": args.qaoa_backend}
    if args.qaoa_backend == "ibm":
        plan["ibm_backend"] = args.ibm_backend or "auto"
    if args.dry_run:
        print(json.dumps(plan, indent=2))
        return
    if args.qaoa_backend == "aer" and args.ibm_backend:
        raise ValueError("--ibm-backend requires --qaoa-backend ibm.")
    if args.qaoa_backend == "aer" and (args.ibm_api_key_file or args.ibm_instance):
        raise ValueError("IBM account options require --qaoa-backend ibm.")
    Q, indices, _ = calcQUBOMatrix(examples, n, states)
    matrix = torch.tensor(Q)
    Q = matrix.numpy().astype(float)
    output = Path(args.qaoa_output) if args.qaoa_output else (
        Path(__file__).resolve().parents[3] / "results/qaoa" / f"run_{time_ns()}.json")
    metadata = {"dataset": name, "dataset_sha256": hashlib.sha256(Path(args.dataset).read_bytes()).hexdigest(),
                "qubo_sha256": hashlib.sha256(np.asarray(Q, dtype="<f8").tobytes()).hexdigest(),
                "qubo_coefficient_dtype": str(matrix.dtype), "variable_order": indices}

    def on_submit(job):
        write_result(output, dict(metadata, status="submitted", **job))
        print(f"IBM job submitted: {job['execution']['job_id']}", flush=True)

    result = solve(Q, reps=args.reps, shots=args.shots, maxiter=maxiter,
                   seed=args.seed,
                   sample_validator=lambda bits: sample_violations(bits, indices, n),
                   ibm_backend=(args.ibm_backend or "auto") if args.qaoa_backend == "ibm" else None,
                   on_submit=on_submit, final_shots=args.final_shots,
                   ibm_api_key_file=args.ibm_api_key_file, ibm_instance=args.ibm_instance,
                   on_checkpoint=lambda data: write_result(output, dict(metadata, status="running", **data)))
    result["adjacency_matrix"] = adjacency_from_bits(result["best_bits"], indices, n)
    result.update(metadata)
    write_result(output, result)
    print(f"QAOA result: {output}")
    if result["best_bits"] is None:
        raise InvalidSampleError("Minimum-energy sample failed constraint validation: "
                                 + "; ".join(result["constraint_violations"]))
    print("Solution adjacency matrix:")
    printAdjMat(n, torch.tensor(result["best_bits"]))
    print(f"QUBO energy: {result['best_energy']}")
