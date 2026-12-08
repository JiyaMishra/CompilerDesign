# BioScript Shared-IR vs. Direct-AST Lowering Ablation Summary

- **Benchmark Suite:** 220 valid G2 BioScript programs (seed `2026`)
- **Category Breakdown:** `transcription_gc`=40, `reverse_complement_gc`=50, `cds_translation`=50, `multi_step_pipeline`=40, `no_start_codon`=20, `no_stop_codon`=20

## 1. Cross-Backend & Functional Agreement

| Comparison | Agreement |
|---|---:|
| Shared-IR Python vs. Direct-AST Python | **220/220** |
| Shared-IR OT-2 vs. Direct-AST OT-2 | **220/220** |
| Shared-IR Python vs. Symbolic OT-2 Well Model | **220/220** |
| Direct-AST Python vs. Symbolic OT-2 Well Model | **220/220** |
| Independent Rosalind Oracle Agreement | **220/220** |

## 2. Lowering Overhead (3 Repetitions × 220 Programs = 660 Measurements)

| Pipeline Path | Mean (μs) | p95 (μs) |
|---|---:|---:|
| Shared-IR (`IR gen + Python codegen + Protocol lowering`) | 56.233 | 82.815 |
| ↳ `IRGenerator` stage only (`ir.py`) | 4.068 | 5.300 |
| Direct-AST (`Direct Python + Direct OT-2 lowering`) | 35.013 | 52.410 |
| **Net Lowering Overhead (Shared-IR − Direct-AST)** | **+21.220 (+60.60%)** | **+30.405** |
| **IR Stage Share of Shared-IR Time** | **7.23%** | — |

## 3. Lowering Code Duplication (Non-Blank, Non-Comment LOC)

| Architecture / Component | Lowering & Dispatch LOC |
|---|---:|
| Shared-IR: `ir.py` (`IRGenerator` single AST decoder) | 76 |
| Shared-IR: `codegen.py` (Python emitter) | 48 |
| Shared-IR: `lab_codegen.py` (Protocol emitter) | 312 |
| **Shared-IR Total** | **436** |
| Direct-AST: `ast_direct_to_python` | 32 |
| Direct-AST: `ast_direct_to_ot2` | 293 |
| **Direct-AST Total (2 independent AST decoders)** | **325** |

## 4. Mutation Analysis (7 Seeded Defects Across 4 Detection Channels)

| ID | Seeded Defect | Scope | Py vs. Protocol | Analyzer vs. Backend | Rosalind | Deck Manager | Detected |
|---|---|---|---:|---:|---:|---:|---:|
| M1 | Transcription identity defect (T not converted to U) | Both (runtime/codegen) | no | YES | YES | no | **YES** |
| M2 | Complement base-pairing defect (non-Watson-Crick mapping) | Both (runtime/codegen) | no | no | YES | no | **YES** |
| M3 | GC content formula defect (measures AT% instead of GC%) | Both (runtime/codegen) | no | no | YES | no | **YES** |
| M4 | Strand polarity check bypassed (3'->5' translation accepted) | Semantic analyzer | no | YES | no | no | **YES** |
| M5 | Reading-frame divisibility check bypassed (7 bp accepted) | Semantic analyzer | no | YES | no | no | **YES** |
| M6 | OT-2 tip-hygiene / deck resource defect (missing DROP_TIP) | OT-2 backend / DeckManager | no | no | no | YES | **YES** |
| M7 | AST-decoding divergence (Direct-AST OT-2 mis-lowers reverse as complement) | Direct-AST only (prevented by Shared-IR) | YES | no | no | no | **YES** |

**Total Mutants Detected:** 7/7
