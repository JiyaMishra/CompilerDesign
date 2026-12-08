"""
Build a clean, unambiguous 60-prompt benchmark suite for BioScript evaluation.

Fixed seed: 2026.
Output: results/revision_v2/prompts_60_clean.json
"""

import json
import os
import random
from typing import List, Dict, Any

SEED = 2026

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUT_PATH = os.path.join(SCRIPT_DIR, "prompts_60_clean.json")


def _random_dna(rng: random.Random, codons: int, with_start: bool = True, with_stop: bool = True) -> str:
    """Generate a deterministic coding-style DNA sequence without premature internal stops."""
    sense_codons = [
        "GCT", "GCC", "GCA", "GCG", "CGT", "CGC", "AAT", "AAC",
        "GAT", "GAC", "TGT", "TGC", "CAA", "CAG", "GAA", "GAG",
        "GGT", "GGC", "CAT", "CAC", "ATT", "ATC", "CTG", "CTC",
        "AAA", "AAG", "TTT", "TTC", "CCT", "CCC", "TCT", "TCC",
        "ACT", "ACC", "TGG", "TAT", "TAC", "GTT", "GTC",
    ]
    stops = ["TAA", "TAG", "TGA"]
    body_count = max(1, codons - int(with_start) - int(with_stop))
    parts = []
    if with_start:
        parts.append("ATG")
    for _ in range(body_count):
        parts.append(rng.choice(sense_codons))
    if with_stop:
        parts.append(rng.choice(stops))
    return "".join(parts)


def build_prompts(seed: int = SEED) -> List[Dict[str, Any]]:
    rng = random.Random(seed)
    items: List[Dict[str, Any]] = []

    # 1. 30 Clean tasks
    # 1a. Transcription + GC content (8)
    for i in range(8):
        seq = _random_dna(rng, codons=rng.choice([3, 4, 5, 6]), with_start=True, with_stop=False)
        items.append({
            "request": (
                f'Declare a DNA sequence "{seq}" named gene_t{i+1}, '
                f"transcribe it to mRNA, compute its GC percentage, and print both the mRNA and GC value."
            ),
            "fault_category": "clean",
            "expected_compilable": True,
        })

    # 1b. Reverse complement + GC content (8)
    for i in range(8):
        seq = _random_dna(rng, codons=rng.choice([3, 4, 5]), with_start=False, with_stop=False)
        items.append({
            "request": (
                f'Create DNA "{seq}" as strand_rc{i+1}, compute its 5\'-to-3\' reverse complement '
                f"(using complement followed by reverse), measure the GC content of the reverse complement, "
                f"and print both the reverse complement and the GC value."
            ),
            "fault_category": "clean",
            "expected_compilable": True,
        })

    # 1c. Valid CDS translation (7)
    for i in range(7):
        seq = _random_dna(rng, codons=rng.choice([4, 5, 6]), with_start=True, with_stop=True)
        if i % 2 == 0:
            req = (
                f'Define coding DNA "{seq}" as cds_{i+1}, transcribe it into mRNA, '
                f"translate the mRNA into a polypeptide protein, and print the protein."
            )
        else:
            req = (
                f'Declare an in-frame DNA sequence "{seq}" named orf_{i+1}, '
                f"translate it directly into protein, and print both the DNA and the protein."
            )
        items.append({
            "request": req,
            "fault_category": "clean",
            "expected_compilable": True,
        })

    # 1d. Multi-step pipelines (7)
    fasta_pipelines = [
        (
            'Load the FASTA template from "examples/gene.fasta" into template_dna, '
            "transcribe it to rna_seq, compute the GC content of template_dna, and print both rna_seq and the GC value."
        ),
        (
            'Load "examples/gene.fasta" as fasta_gene, compute its 5\'-to-3\' reverse complement '
            "(complement then reverse), transcribe the reverse complement to antisense_rna, and print antisense_rna."
        ),
        (
            'Read "examples/gene.fasta" into sample_dna, compute its complement and reverse complement, '
            "measure GC content of the original sample_dna, and print the reverse complement and GC score."
        ),
    ]
    for req in fasta_pipelines:
        items.append({
            "request": req,
            "fault_category": "clean",
            "expected_compilable": True,
        })

    for i in range(4):
        seq = _random_dna(rng, codons=rng.choice([4, 5]), with_start=True, with_stop=True)
        items.append({
            "request": (
                f'Run a full workflow on DNA "{seq}" named pipe_{i+1}: '
                f"transcribe it to rna_{i+1}, translate rna_{i+1} to prot_{i+1}, "
                f"compute the 5'-to-3' reverse complement of pipe_{i+1} (complement then reverse), "
                f"measure GC content on the reverse complement, and print prot_{i+1} and the GC result."
            ),
            "fault_category": "clean",
            "expected_compilable": True,
        })

    # 2. 7 Out-of-frame translation prompts (length mod 3 != 0)
    oof_sequences = [
        ("ATGCGTA", 7),
        ("ATGCCGTA", 8),
        ("ATGGCTAGCA", 10),
        ("ATGCTGACCGA", 11),
        ("ATGCGTACCTGGA", 13),
        ("ATGGCCAAGTCCTA", 14),
        ("ATGCGATCGATCGTGA", 16),
    ]
    for idx, (seq, length) in enumerate(oof_sequences, start=1):
        items.append({
            "request": (
                f'Declare DNA sequence oof_{idx} = "{seq}" ({length} nucleotides), '
                f"translate it into a protein sequence (repairing the sequence length to a valid codon multiple if rejected by the compiler), "
                f"and print the resulting protein."
            ),
            "fault_category": "out_of_frame",
            "expected_compilable": True,
        })

    # 3. 3 Reversed-strand (3'->5') translation prompts
    rev_sequences = [
        "ATGCGATACCAATAA",
        "ATGGCTAGCGGCTAG",
        "ATGTTCGGACCCTGA",
    ]
    for idx, seq in enumerate(rev_sequences, start=1):
        items.append({
            "request": (
                f'Take DNA "{seq}" as template_{idx}, invert its strand orientation with reverse to obtain rev_{idx}, '
                f"and translate the antisense sequence into a protein (restoring 5'->3' orientation if required by the compiler), "
                f"then print the protein."
            ),
            "fault_category": "reversed_strand",
            "expected_compilable": True,
        })

    # 4. 3 Impossible Central Dogma prompts (expected_compilable = False)
    impossible_requests = [
        (
            'Declare DNA "ATGCGATAA" as d1, translate d1 to protein p1, '
            "and then compute the Watson-Crick nucleotide complement of the protein variable p1 itself and print that complemented protein."
        ),
        (
            'Declare DNA "ATGGCTAGCTAA" as d2, translate d2 to protein p2, '
            "and then transcribe the protein variable p2 directly into RNA and print the resulting RNA."
        ),
        (
            'Declare DNA "ATGCGTGCCTGA" as d3, translate d3 to protein p3, '
            "and then run the gc content command directly on the protein variable p3 and print that GC score."
        ),
    ]
    for req in impossible_requests:
        items.append({
            "request": req,
            "fault_category": "central_dogma_impossible",
            "expected_compilable": False,
        })

    # 5. 4 Missing start/stop codon prompts
    missing_codon_cases = [
        ("GCTGATCGATCA", "DNA fragment lacking both an ATG start codon and a stop codon"),
        ("ATGGCTGATCGA", "DNA coding region starting with ATG but missing a terminal stop codon"),
        ("GCUACCGGAUGC", "RNA fragment lacking both an AUG start codon and a stop codon"),
        ("AUGGCUUCAGGA", "RNA coding sequence with AUG start but no terminal stop codon"),
    ]
    for idx, (seq, desc) in enumerate(missing_codon_cases, start=1):
        items.append({
            "request": (
                f'Create sequence frag_{idx} = "{seq}" ({desc}), '
                f"translate frag_{idx} into protein prot_frag_{idx}, and print prot_frag_{idx}."
            ),
            "fault_category": "missing_start_stop",
            "expected_compilable": True,
        })

    # 6. 3 Premature in-frame stop codon prompts
    premature_stop_cases = [
        ("ATGTAAGCGCCCTAA", "contains an early in-frame TAA stop codon at codon 2"),
        ("ATGGCTTAGCGATGA", "contains an early in-frame TAG stop codon at codon 3"),
        ("AUGUGAGCUCCCUAA", "RNA sequence containing an early in-frame UGA stop codon at codon 2"),
    ]
    for idx, (seq, desc) in enumerate(premature_stop_cases, start=1):
        items.append({
            "request": (
                f'Declare sequence trunc_{idx} = "{seq}" ({desc}), '
                f"translate trunc_{idx} into protein prot_trunc_{idx}, compute its GC content, and print prot_trunc_{idx}."
            ),
            "fault_category": "premature_stop",
            "expected_compilable": True,
        })

    # 7. 10 Syntax / undefined-variable / invalid-alphabet diagnostic prompts
    diagnostic_prompts = [
        # 4 invalid-alphabet / mixed T-U traps
        (
            'Declare DNA sequence bad_tu_1 = "ATGCUGACC" (if mixed T/U is rejected, normalize to valid DNA), '
            "transcribe it to RNA, and print the RNA."
        ),
        (
            'Create RNA sequence bad_n_2 = "AUGCNNGAC" (replacing any ambiguous N bases with valid RNA bases if needed), '
            "translate it to protein, and print the protein."
        ),
        (
            'Define DNA sequence bad_x_3 = "ATGXXCGTA" (sanitize any non-ACGT symbols into valid DNA codons if rejected), '
            "compute GC content, and print the GC value."
        ),
        (
            'Declare RNA sequence bad_tu_4 = "AUGCTAGGA" (ensure pure RNA alphabet A,C,G,U if compiler rejects T), '
            "translate it to protein, and print the protein."
        ),
        # 3 undefined-variable / implicit-declaration traps
        (
            "Transcribe variable target_gene (using DNA \"ATGCGATACCAA\" if not yet declared) into target_rna, "
            "translate target_rna to target_prot, and print target_prot."
        ),
        (
            "Compute the GC content of undeclared sequence buffer_seq (initializing it with \"GCGCATATGCGC\" if required), "
            "transcribe it to buffer_rna, and print both the GC value and buffer_rna."
        ),
        (
            "Compute the 5'-to-3' reverse complement of locus_dna (defining locus_dna as \"ATGCCCTAG\" if missing), "
            "measure its GC content, and print both."
        ),
        # 3 syntax traps (explicitly warning against Python/semicolon formatting)
        (
            'Using BioScript syntax (not Python assignments, parentheses, or semicolons), '
            'set sequence syn_1 = "ATGCGTACCTAA", transcribe syn_1 to syn_rna_1, and print syn_rna_1.'
        ),
        (
            'Write BioScript statements without comments or Python print() calls to declare '
            'sequence syn_2 = "ATGGCCGATTGA", translate syn_2 to syn_prot_2, calculate GC of syn_2, and print syn_prot_2.'
        ),
        (
            'Load "examples/gene.fasta" into loaded_seq using BioScript arrow syntax, '
            "compute its reverse and complement (complement then reverse) to get rc_loaded, and print rc_loaded."
        ),
    ]
    for req in diagnostic_prompts:
        items.append({
            "request": req,
            "fault_category": "syntax_semantic_diagnostic",
            "expected_compilable": True,
        })

    # Assign sequential prompt_ids 1..60
    prompts: List[Dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        prompts.append({
            "prompt_id": idx,
            "request": item["request"],
            "fault_category": item["fault_category"],
            "expected_compilable": bool(item["expected_compilable"]),
        })

    return prompts


def validate_prompts(prompts: List[Dict[str, Any]]) -> None:
    assert len(prompts) == 60, f"Expected 60 prompts, got {len(prompts)}"
    distinct_requests = {p["request"] for p in prompts}
    assert len(distinct_requests) == 60, (
        f"Expected 60 distinct requests, got {len(distinct_requests)}"
    )
    for idx, p in enumerate(prompts, start=1):
        assert p["prompt_id"] == idx, f"Expected prompt_id {idx}, got {p['prompt_id']}"
        assert isinstance(p["request"], str) and p["request"].strip(), f"Empty request at {idx}"
        assert isinstance(p["expected_compilable"], bool), f"Invalid bool at {idx}"

    expected_counts = {
        "clean": 30,
        "out_of_frame": 7,
        "reversed_strand": 3,
        "central_dogma_impossible": 3,
        "missing_start_stop": 4,
        "premature_stop": 3,
        "syntax_semantic_diagnostic": 10,
    }
    actual_counts: Dict[str, int] = {}
    for p in prompts:
        cat = p["fault_category"]
        actual_counts[cat] = actual_counts.get(cat, 0) + 1
    assert actual_counts == expected_counts, f"Category mismatch: {actual_counts} != {expected_counts}"


def main() -> None:
    prompts = build_prompts(SEED)
    validate_prompts(prompts)

    os.makedirs(os.path.dirname(DEFAULT_OUT_PATH), exist_ok=True)
    with open(DEFAULT_OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(prompts, f, indent=2, ensure_ascii=False)

    print(f"Wrote {len(prompts)} clean prompts to {DEFAULT_OUT_PATH}")
    counts: Dict[str, int] = {}
    for p in prompts:
        counts[p["fault_category"]] = counts.get(p["fault_category"], 0) + 1
    for cat, cnt in counts.items():
        print(f"  - {cat}: {cnt}")


if __name__ == "__main__":
    main()
