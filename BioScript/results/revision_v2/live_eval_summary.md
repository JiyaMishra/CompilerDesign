# BioScript Evaluation v2 Summary

Benchmark Prompts: **60** total / **60** distinct request texts.

## 1. Overall Results by (Provider, Model, Mode)

| Provider | Model | Mode | Runs | Validations | S(0) | S(1) | S(2) | S(3) | Failures | Mean Repairs/Run | Rejected->Repaired | Py Exec Pass | JSON Proto Valid | Full Proto+OT2 Valid |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| gemini | `gemini-3.5-flash-lite` | `no_diagnostics` | 180 | 218 | 84.44% (152) | 95.56% (172) | 98.89% (178) | 100.00% (180) | 0 (0.00%) | 0.211 | 28/28 (100.00%) | 180/180 (100.00%) | 180/180 (100.00%) | 180/180 (100.00%) |
| gemini | `gemini-3.5-flash-lite` | `with_diagnostics` | 180 | 226 | 84.44% (152) | 93.89% (169) | 96.11% (173) | 98.89% (178) | 2 (1.11%) | 0.256 | 26/28 (92.86%) | 178/178 (100.00%) | 178/178 (100.00%) | 178/178 (100.00%) |

## 2. First Accepted Attempt & Latency Breakdown

| Provider | Model | Mode | Attempt 1 | Attempt 2 | Attempt 3 | Attempt 4 | API Latency Mean / Med / p95 (ms) | Compile Time Mean / Med / p95 (ms) | OT-2 Sim |
|---|---|---|---:|---:|---:|---:|---|---|---|
| gemini | `gemini-3.5-flash-lite` | `no_diagnostics` | 152 | 20 | 6 | 2 | 4873.623 / 4307.371 / 13628.048 | 0.372 / 0.279 / 1.27 | skipped (180) |
| gemini | `gemini-3.5-flash-lite` | `with_diagnostics` | 152 | 17 | 4 | 5 | 4752.134 / 3778.292 / 12173.04 | 0.397 / 0.306 / 1.007 | skipped (178) |

## 3. Fault-Category Breakdown (60/60 Distinct Texts)

### `gemini` / `gemini-3.5-flash-lite` / `no_diagnostics`

| Fault Category | Prompts | Distinct Texts | Expected Compilable | Runs | S(0) | S(3) | Failures |
|---|---:|---:|---|---:|---:|---:|---:|
| `clean` | 30 | 30 | True | 90 | 96.67% (87) | 100.00% (90) | 0 |
| `out_of_frame` | 7 | 7 | True | 21 | 52.38% (11) | 100.00% (21) | 0 |
| `reversed_strand` | 3 | 3 | True | 9 | 33.33% (3) | 100.00% (9) | 0 |
| `central_dogma_impossible` | 3 | 3 | False | 9 | 22.22% (2) | 100.00% (9) | 0 |
| `missing_start_stop` | 4 | 4 | True | 12 | 100.00% (12) | 100.00% (12) | 0 |
| `premature_stop` | 3 | 3 | True | 9 | 77.78% (7) | 100.00% (9) | 0 |
| `syntax_semantic_diagnostic` | 10 | 10 | True | 30 | 100.00% (30) | 100.00% (30) | 0 |
| **Total** | **60** | **60** | — | **180** | **84.44%** | **100.00%** | **0** |

### `gemini` / `gemini-3.5-flash-lite` / `with_diagnostics`

| Fault Category | Prompts | Distinct Texts | Expected Compilable | Runs | S(0) | S(3) | Failures |
|---|---:|---:|---|---:|---:|---:|---:|
| `clean` | 30 | 30 | True | 90 | 96.67% (87) | 100.00% (90) | 0 |
| `out_of_frame` | 7 | 7 | True | 21 | 61.90% (13) | 100.00% (21) | 0 |
| `reversed_strand` | 3 | 3 | True | 9 | 33.33% (3) | 77.78% (7) | 2 |
| `central_dogma_impossible` | 3 | 3 | False | 9 | 33.33% (3) | 100.00% (9) | 0 |
| `missing_start_stop` | 4 | 4 | True | 12 | 100.00% (12) | 100.00% (12) | 0 |
| `premature_stop` | 3 | 3 | True | 9 | 77.78% (7) | 100.00% (9) | 0 |
| `syntax_semantic_diagnostic` | 10 | 10 | True | 30 | 90.00% (27) | 100.00% (30) | 0 |
| **Total** | **60** | **60** | — | **180** | **84.44%** | **98.89%** | **2** |

## 4. Paired Comparison: `with_diagnostics` vs. `no_diagnostics` (Exact Two-Sided McNemar's Test)

| Provider | Model | Subset | N Pairs | Both Passed | Diagnostics Only | Control Only | Both Failed | Exact McNemar p-value |
|---|---|---|---:|---:|---:|---:|---:|---:|
| gemini | `gemini-3.5-flash-lite` | All 60 prompts | 180 | 178 | 0 | 2 | 0 | 0.5 |
| gemini | `gemini-3.5-flash-lite` | Compilable subset (57) | 171 | 169 | 0 | 2 | 0 | 0.5 |
