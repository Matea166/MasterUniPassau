from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from qiskit.providers.fake_provider import GenericBackendV2
from qiskit_ibm_runtime.exceptions import IBMRuntimeError

from scripts import run_ibm_smoke as smoke


class IbmSmokeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.secret = secrets.token_urlsafe(32)
        self.key = self.root / "ibm_api_key.txt"
        self.key.write_text(self.secret + "\n")
        self.key.chmod(0o600)

    def run_smoke(self, arguments):
        output = self.root / "results"
        with patch.object(sys, "argv", ["run_ibm_smoke.py", "--output-dir", str(output)] + arguments), \
             redirect_stdout(io.StringIO()) as console:
            code = smoke.main()
        with ZipFile(next(output.glob("*.zip"))) as bundle:
            self.assertIsNone(bundle.testzip())
            files = {Path(name).name: bundle.read(name) for name in bundle.namelist()}
        self.assertNotIn(self.secret, console.getvalue())
        for data in files.values():
            self.assertNotIn(self.secret.encode(), data)
        return code, files

    @staticmethod
    def fixed_ibm_counts(counts):
        def sample(circuit, sampler, shots, info, submitted):
            metadata = {"backend": "local-test", "job_id": "mock-job"}
            submitted(metadata)
            return counts, metadata
        return sample

    def test_ideal_aer_exports_real_results(self):
        with patch("qiskit_ibm_runtime.QiskitRuntimeService") as service:
            code, files = self.run_smoke(["--qaoa-backend", "aer"])
            service.assert_not_called()
        self.assertEqual(code, 0)
        result = json.loads(files["result.json"])
        manifest = json.loads(files["run.json"])
        self.assertEqual(result["qubits"], 7)
        self.assertEqual(manifest["qubits"], len(result["variable_order"]))
        self.assertEqual(result["optimizer"], "COBYLA")
        self.assertGreater(result["evaluations"], 0)
        self.assertEqual(result["max_evaluations"], 30)
        self.assertLessEqual(result["evaluations"], 30)
        self.assertEqual(result["training_shots"], 1024 * result["evaluations"])
        self.assertEqual(sum(result["counts"].values()), 1024)
        self.assertEqual(result["parameter_training"], "ideal Aer simulation")
        self.assertEqual(result["aer_noise"], {"model": "none"})
        self.assertEqual(manifest["dataset"]["columns"], ["Rain", "WetGrass"])
        self.assertEqual(manifest["dataset"]["rows"], 10)
        self.assertEqual(len(files["WetGrass_smoke.txt"].decode().splitlines()) - 3, 10)
        self.assertEqual(manifest["max_ibm_jobs"], 0)
        self.assertTrue(manifest["source_sha256"])
        self.assertTrue(manifest["versions"])
        self.assertIn("WetGrass_smoke.txt", files)

    def test_explicit_optimizer_budget_remains_available(self):
        for reps, initial in ((1, [0.5, -0.5]), (2, [0.25, 0.75, -0.75, -0.25])):
            with self.subTest(reps=reps):
                result = smoke.qaoa_solver.solve([[1.0]], reps=reps, shots=64, maxiter=8)
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["max_evaluations"], 8)
                self.assertGreater(result["evaluations"], 0)
                self.assertLessEqual(result["evaluations"], 8)
                self.assertEqual(sum(result["counts"].values()), 64)
                self.assertEqual(result["history"][0]["angles"], initial)
                self.assertEqual(result["initialization"], "linear_ramp")
                self.assertEqual(result["initial_angles"], initial)

    def test_qpu_measurements_drive_optimization_with_configurable_layers_and_budget(self):
        backend = GenericBackendV2(1, basis_gates=["id", "rz", "sx", "x"], seed=42)
        with patch("qiskit_ibm_runtime.QiskitRuntimeService") as service, \
             patch("qiskit_ibm_runtime.SamplerV2") as sampler, \
             patch("qiskit_aer.AerSimulator", side_effect=AssertionError("IBM must not use Aer")), \
             patch("qiskit_aer.primitives.SamplerV2", side_effect=AssertionError("IBM must not use Aer")):
            service.return_value.backend.return_value = backend
            jobs = []

            def run(circuits, shots):
                from unittest.mock import MagicMock
                index = len(jobs)
                job = MagicMock()
                job.job_id.return_value = f"job-{index}"
                # Q=[[2]]: first mean is 2, all later means are 0.5.
                counts = {"1": shots} if index == 0 else {"0": 3 * shots // 4, "1": shots // 4}
                job.result.return_value = [SimpleNamespace(data=SimpleNamespace(
                    meas=SimpleNamespace(get_counts=lambda: counts)))]
                job.metrics.return_value = {}
                job.usage.return_value = 0.25
                jobs.append(job)
                return job

            sampler.return_value.run.side_effect = run
            result = smoke.qaoa_solver.solve([[2.0]], reps=2, shots=64, final_shots=128,
                                             maxiter=8, ibm_backend=backend.name)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["reps"], 2)
        self.assertEqual(result["max_evaluations"], 8)
        self.assertLessEqual(result["evaluations"], 8)
        self.assertEqual(result["history"][0]["mean_energy"], 2.0)
        self.assertEqual(result["training_mean_energy"], 0.5)
        self.assertEqual(result["angles"], result["history"][1]["angles"])
        self.assertEqual(result["best_bits"], [0])
        self.assertEqual(result["best_energy"], 0)
        self.assertEqual(result["final_shots"], 128)
        self.assertEqual(result["training_shots"], 64 * result["evaluations"])
        self.assertEqual(result["qpu_seconds"], 0.25 * len(jobs))
        self.assertEqual([j["job_id"] for j in result["jobs"]],
                         [f"job-{i}" for i in range(len(jobs))])
        self.assertEqual(result["initial_angles"], [0.25, 0.75, -0.75, -0.25])

    def test_qpu_failure_preserves_completed_evaluations_and_pending_job(self):
        backend = GenericBackendV2(1, basis_gates=["id", "rz", "sx", "x"], seed=42)
        checkpoints = []
        with patch("qiskit_ibm_runtime.QiskitRuntimeService") as service, \
             patch("qiskit_ibm_runtime.SamplerV2") as sampler:
            from unittest.mock import MagicMock
            service.return_value.backend.return_value = backend
            completed = MagicMock()
            completed.job_id.return_value = "completed-job"
            completed.result.return_value = [SimpleNamespace(data=SimpleNamespace(
                meas=SimpleNamespace(get_counts=lambda: {"0": 64})))]
            completed.metrics.return_value = {}
            failed = MagicMock()
            failed.job_id.return_value = "pending-job"
            failed.result.side_effect = RuntimeError("retrieval failed")
            sampler.return_value.run.side_effect = [completed, failed]
            with self.assertRaisesRegex(RuntimeError, "retrieval failed"):
                smoke.qaoa_solver.solve([[1.0]], shots=64, maxiter=4, ibm_backend=backend.name,
                    on_submit=lambda data: checkpoints.append(json.loads(json.dumps(data))))
        last = checkpoints[-1]
        self.assertEqual([job["job_id"] for job in last["jobs"]], ["completed-job", "pending-job"])
        self.assertEqual([job["status"] for job in last["jobs"]], ["completed", "submitted"])
        self.assertEqual(last["history"][0]["mean_energy"], 0)

    def test_qaoa_cli_rejects_removed_noise_option(self):
        run = subprocess.run(
            [sys.executable, "-m", "bnslqa", "solve", "unused", "QAOA",
             "--aer-noise", "depolarizing"],
            cwd=smoke.ROOT, capture_output=True, text=True,
        )
        self.assertEqual(run.returncode, 2)
        self.assertIn("unrecognized arguments: --aer-noise", run.stderr)

    def test_cli_rejects_invalid_minimum_even_when_valid_sample_is_available(self):
        with redirect_stdout(io.StringIO()):
            dataset, _ = smoke.prepare_dataset(self.root, "wetgrass-100")
        output = self.root / "failed_result.json"
        rejected = [0, 0, 0, 0, 0, 1, 0, 1, 1, 0, 0, 0,
                    0, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1, 0, 1, 1]
        valid = [0] * 12 + [0, 1] * 4 + [1] * 6
        counts = {"".join(map(str, rejected[::-1])): 1,
                  "".join(map(str, valid[::-1])): 1023}
        program = (
            "from bnslqa.solvers import qaoa_solver\n"
            "qaoa_solver.prepare_ibm = lambda circuit, *a, **k: (circuit, None, {})\n"
            "def sample(circuit, sampler, shots, info, submitted):\n"
            " metadata = {'backend':'local-test', 'job_id':'mock-job'}\n"
            " submitted(metadata)\n"
            " return " + repr(counts) + ", metadata\n"
            "qaoa_solver.sample_ibm = sample\n"
            "from bnslqa.__main__ import main\n"
            "main()\n"
        )
        run = subprocess.run(
            [sys.executable, "-c", program, "solve", str(dataset), "QAOA",
             "--qaoa-backend", "ibm", "--qaoa-output", str(output), "--maxiter", "4"],
            cwd=smoke.ROOT, capture_output=True, text=True,
        )
        self.assertEqual(run.returncode, 3)
        self.assertIn("ordering transitivity", run.stderr)
        self.assertNotIn("Solution adjacency matrix:", run.stdout)
        result = json.loads(output.read_text())
        self.assertEqual(result["status"], "no_valid_graph")
        self.assertEqual(result["counts"], counts)
        self.assertIsNone(result["adjacency_matrix"])
        self.assertEqual(result["rejected_bits"], rejected)
        self.assertIsNone(result["best_bits"])

    def test_all_solvers_validate_complete_selected_sample(self):
        import dimod
        from bnslqa.__main__ import main
        from bnslqa.solvers import annealing_solver
        from bnslqa.solvers.qubo_matrix import calcQUBOMatrix
        from bnslqa.solvers.solver_utils import getData

        with redirect_stdout(io.StringIO()):
            dataset, _ = smoke.prepare_dataset(self.root, "wetgrass-100")
        examples, n, states, _, _ = getData(str(dataset))
        Q, indices, _ = calcQUBOMatrix(examples, n, states)
        valid = [1, 1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0,
                 0, 1, 1, 0, 0, 0, 1, 0, 1, 1, 1, 1, 1, 1]
        cases = [("valid", {}, None),
                 ("slack", {12: 1}, "parent-count helper"),
                 ("transitivity", {22: 0}, "ordering transitivity"),
                 ("consistency", {20: 0}, "edge-order consistency"),
                 ("three_parents", {2: 1, 5: 1, 18: 0}, "parent limit"),
                 ("cycle", {9: 1, 12: 1, 13: 0}, "cycle")]
        for solver in ("SA", "SQA", "QAOA"):
            for name, changes, cause in cases:
                with self.subTest(solver=solver, case=name):
                    bits = valid.copy()
                    for position, value in changes.items():
                        bits[position] = value
                    energy = sum(bits[i] * Q[i][j] * bits[j]
                                 for i in range(len(bits)) for j in range(len(bits)))
                    samples = dimod.SampleSet.from_samples(dict(zip(indices, bits)),
                                                          dimod.BINARY, energy=[energy])
                    counts = {"".join(map(str, bits[::-1])): 64}
                    output = self.root / f"{solver}_{name}.json"
                    storage = self.root / "tests/tests_anneal.csv"
                    storage.parent.mkdir(exist_ok=True)
                    storage.write_text("previous results\n")
                    argv = ["bnslqa", "solve", str(dataset), solver, "--reads", "64",
                            "--shots", "64", "--maxiter", "4", "--qaoa-backend", "ibm",
                            "--qaoa-output", str(output)]
                    code = 0
                    previous = Path.cwd()
                    try:
                        os.chdir(self.root)
                        with patch.object(sys, "argv", argv), \
                             patch.object(annealing_solver, "getSampler") as sampler, \
                             patch.object(smoke.qaoa_solver, "prepare_ibm",
                                          side_effect=lambda circuit, *a, **k: (circuit, None, {})), \
                             patch.object(smoke.qaoa_solver, "sample_ibm",
                                          side_effect=self.fixed_ibm_counts(counts)), \
                             redirect_stdout(io.StringIO()) as console, \
                             patch("sys.stderr", new_callable=io.StringIO) as errors:
                            sampler.return_value.sample_qubo.return_value = samples
                            try:
                                main()
                            except SystemExit as error:
                                code = error.code
                    finally:
                        os.chdir(previous)
                    if cause is None:
                        self.assertEqual(code, 0)
                        self.assertIn("Solution adjacency matrix:", console.getvalue())
                        if solver == "QAOA":
                            result = json.loads(output.read_text())
                            self.assertEqual(result["constraint_violations"], [])
                            self.assertEqual(result["best_bits"], valid)
                        else:
                            self.assertGreater(storage.stat().st_size, len("previous results\n"))
                    else:
                        self.assertEqual(code, 3)
                        self.assertIn(cause, errors.getvalue())
                        self.assertNotIn("Solution adjacency matrix:", console.getvalue())
                        self.assertEqual(storage.read_text(), "previous results\n")
                        if solver == "QAOA":
                            result = json.loads(output.read_text())
                            self.assertIsNone(result["adjacency_matrix"])
                            self.assertIsNone(result["best_bits"])
                            self.assertEqual(result["rejected_bits"], bits)
                            self.assertIn(cause, " ".join(result["constraint_violations"]))

    def test_smoke_preserves_failed_run_without_a_valid_graph(self):
        with patch.object(smoke.qaoa_solver, "prepare_ibm",
                          side_effect=lambda circuit, *a, **k: (circuit, None, {})), \
             patch.object(smoke.qaoa_solver, "sample_ibm",
                          side_effect=self.fixed_ibm_counts({"0000011": 1024})):
            code, files = self.run_smoke([])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(files["run.json"])["status"], "failed")
        result = json.loads(files["result.json"])
        self.assertEqual(result["status"], "no_valid_graph")
        self.assertEqual(result["counts"], {"0000011": 1024})

    def check_ibm(self, fail=False, automatic=False, metrics_fail=False, usage_fail=False,
                  invalid_timestamps=False):
        backend = GenericBackendV2(7, basis_gates=["id", "rz", "sx", "x", "cx"], seed=42)
        with patch("qiskit_ibm_runtime.QiskitRuntimeService") as service, \
             patch("qiskit_ibm_runtime.SamplerV2") as sampler, \
             patch("qiskit_aer.AerSimulator", side_effect=AssertionError("IBM must not use Aer")), \
             patch("qiskit_aer.primitives.SamplerV2", side_effect=AssertionError("IBM must not use Aer")):
            service.return_value.backend.return_value = backend
            service.return_value.least_busy.return_value = backend
            job = sampler.return_value.run.return_value
            job.job_id.return_value = "local-test-job"
            job.result.return_value[0].data.meas.get_counts.return_value = {"1011001": 1024}
            job.metrics.return_value = {
                "timestamps": {"created": "2026-11-22T10:00:00Z", "finished": "2026-11-22T10:00:25Z"},
                "usage": {"quantum_seconds": 1.25},
            }
            job.usage.return_value = 1.25
            if invalid_timestamps:
                job.metrics.return_value["timestamps"]["finished"] = "not-a-date"
            if metrics_fail:
                job.metrics.side_effect = IBMRuntimeError("Metrics unavailable")
            if usage_fail:
                job.usage.side_effect = IBMRuntimeError("Usage unavailable")
            if fail:
                job.result.side_effect = RuntimeError("Retrieval failed: " + self.secret)
            arguments = ["--ibm-instance", "test-instance", "--ibm-api-key-file", str(self.key)]
            if not automatic:
                arguments.extend(["--ibm-backend", backend.name])
            code, files = self.run_smoke(arguments)
            self.assertEqual(service.call_args.kwargs,
                             {"channel": "ibm_quantum_platform", "token": self.secret, "instance": "test-instance"})
            service.save_account.assert_not_called()
            expected_calls = 1 if fail else json.loads(files["result.json"])["evaluations"] + 1
            self.assertEqual(sampler.return_value.run.call_count, expected_calls)
            self.assertEqual(sampler.return_value.run.call_args.kwargs["shots"], 1024)
            if automatic:
                service.return_value.least_busy.assert_called_once_with(
                    operational=True, simulator=False, min_num_qubits=7)
        result = json.loads(files["result.json"])
        manifest = json.loads(files["run.json"])
        self.assertEqual(result["execution"]["job_id"], "local-test-job")
        self.assertEqual(code, 1 if fail else 0)
        self.assertEqual(manifest["status"], "failed" if fail else "completed")
        if not fail:
            self.assertEqual(result["parameter_training"], "IBM QPU sampling")
            self.assertIsNone(result["aer_noise"])
            self.assertLessEqual(result["evaluations"], 30)
            self.assertGreater(result["evaluations"], 0)
            self.assertEqual(len(result["jobs"]), result["evaluations"] + 1)
            self.assertEqual([j["phase"] for j in result["jobs"]],
                             ["training"] * result["evaluations"] + ["final"])
            self.assertTrue(all(j["status"] == "completed" for j in result["jobs"]))
            self.assertEqual(manifest["max_ibm_jobs"], 31)
            self.assertEqual(result["adjacency_matrix"], [[0, 1], [0, 0]])
            matrix_lines = files["run.log"].decode().split("Solution adjacency matrix:\n", 1)[1].splitlines()[:2]
            self.assertEqual([json.loads(line) for line in matrix_lines], result["adjacency_matrix"])
        if not fail and not metrics_fail and not invalid_timestamps:
            self.assertEqual(result["execution"]["elapsed_seconds"], 25.0)
            self.assertIn(b"Total job time: 25.0000 s", files["run.log"])
        if not fail and not usage_fail:
            self.assertEqual(result["execution"]["qpu_seconds"], 1.25)
            self.assertIn(b"QPU usage time: 1.2500 s", files["run.log"])
        if metrics_fail:
            self.assertEqual(result["execution"]["metrics_status"], "unavailable")
        if usage_fail:
            self.assertEqual(result["execution"]["usage_status"], "unavailable")
        if invalid_timestamps:
            self.assertEqual(result["execution"]["timestamps_status"], "invalid")
        if fail:
            self.assertEqual(result["status"], "submitted")
            self.assertEqual(result["jobs"][0]["phase"], "training")
            self.assertEqual(result["jobs"][0]["job_id"], "local-test-job")
            self.assertIn("[REDACTED]", manifest["error"])

    def test_ibm_key_file_and_qpu_training_budget(self):
        self.check_ibm()

    def test_ibm_selects_a_suitable_backend(self):
        self.check_ibm(automatic=True)

    def test_ibm_keeps_results_when_metrics_are_unavailable(self):
        self.check_ibm(metrics_fail=True)

    def test_ibm_keeps_results_when_usage_is_unavailable(self):
        self.check_ibm(usage_fail=True)

    def test_ibm_keeps_results_when_timestamps_are_invalid(self):
        self.check_ibm(invalid_timestamps=True)

    def test_ibm_uses_saved_account(self):
        backend = GenericBackendV2(7, basis_gates=["id", "rz", "sx", "x", "cx"], seed=42)
        with patch("qiskit_ibm_runtime.QiskitRuntimeService") as service, \
             patch("qiskit_ibm_runtime.SamplerV2") as sampler, \
             patch("qiskit_aer.AerSimulator", side_effect=AssertionError("IBM must not use Aer")), \
             patch("qiskit_aer.primitives.SamplerV2", side_effect=AssertionError("IBM must not use Aer")):
            service.return_value.least_busy.return_value = backend
            job = sampler.return_value.run.return_value
            job.job_id.return_value = "local-test-job"
            job.result.return_value[0].data.meas.get_counts.return_value = {"1101000": 1024}
            code, files = self.run_smoke([])
            self.assertEqual(service.call_args.kwargs, {})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(files["result.json"])["status"], "completed")

    def test_ibm_retrieval_failure_preserves_job_id(self):
        self.check_ibm(fail=True)


if __name__ == "__main__":
    unittest.main()
