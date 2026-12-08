"""
Self-Contained Offline Ablation Suite: Shared-IR vs. Direct-AST Lowering in BioScript.

Compares:
  - Shared-IR Pipeline: ir.py (IRGenerator) + codegen.py (CodeGenerator) + lab_codegen.py (LabCodeGenerator)
  - Direct-AST Path: ast_direct_to_python(ast, symbol_table) + ast_direct_to_ot2(ast, symbol_table, deck_manager)

Does NOT modify any existing production compiler files.
Saves outputs to:
  - results/revision_v2/ir_ablation_summary.json
  - results/revision_v2/ir_ablation_summary.md
"""

import contextlib
import copy
import inspect
import io
import json
import math
import os
import random
import re
import statistics
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

BIOSCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if BIOSCRIPT_DIR not in sys.path:
    sys.path.insert(0, BIOSCRIPT_DIR)

os.chdir(BIOSCRIPT_DIR)

from parser import parser
from semantic import BiologicalTypeError, SemanticAnalyzer
from symbol_table import BioType, Strand, SymbolTable
from ir import IRGenerator
from codegen import CodeGenerator
from lab_codegen import DeckManager, LabCodeGenerator
from runtime import bioscript_runtime as bio_rt


SEED = 2026
OUT_DIR = os.path.join(BIOSCRIPT_DIR, "results", "revision_v2")
OUT_JSON = os.path.join(OUT_DIR, "ir_ablation_summary.json")
OUT_MD = os.path.join(OUT_DIR, "ir_ablation_summary.md")


# =====================================================================
# 1. Deterministic 220-Program Valid G2 Benchmark Suite (Seed 2026)
# =====================================================================

DNA_SENSE_CODONS = [
    "GCT", "GCC", "GCA", "GCG", "CGT", "CGC", "AAT", "AAC",
    "GAT", "GAC", "TGT", "TGC", "CAA", "CAG", "GAA", "GAG",
    "GGT", "GGC", "CAT", "CAC", "ATT", "ATC", "CTG", "CTC",
    "AAA", "AAG", "TTT", "TTC", "CCT", "CCC", "TCT", "TCC",
    "ACT", "ACC", "TGG", "TAT", "TAC", "GTT", "GTC",
]
DNA_NON_START_CODONS = [c for c in DNA_SENSE_CODONS if c != "ATG"]
DNA_STOPS = ["TAA", "TAG", "TGA"]


def _dna_to_rna(seq: str) -> str:
    return seq.replace("T", "U")


def _gen_codon_seq(
    rng: random.Random,
    total_codons: int,
    start: bool,
    stop: bool,
    is_rna: bool = False,
) -> str:
    body_n = total_codons - int(start) - int(stop)
    codons: List[str] = []
    if start:
        codons.append("ATG")
    else:
        codons.append(rng.choice(DNA_NON_START_CODONS))
        body_n -= 1
    for _ in range(max(0, body_n)):
        codons.append(rng.choice(DNA_SENSE_CODONS))
    if stop:
        codons.append(rng.choice(DNA_STOPS))
    else:
        codons.append(rng.choice(DNA_SENSE_CODONS))
    dna = "".join(codons)
    return _dna_to_rna(dna) if is_rna else dna


def build_220_g2_suite(seed: int = SEED) -> List[Dict[str, Any]]:
    rng = random.Random(seed)
    programs: List[Dict[str, Any]] = []
    seen_code = set()

    def add_prog(category: str, code: str) -> None:
        clean_code = "\n".join(line.strip() for line in code.strip().splitlines() if line.strip())
        assert clean_code not in seen_code, f"Duplicate generated program in {category}"
        seen_code.add(clean_code)
        programs.append({
            "program_id": len(programs) + 1,
            "category": category,
            "code": clean_code,
        })

    # 1. 40 transcription + GC (38 sequence literals + 2 FASTA loads to cover all 8 statements)
    for i in range(40):
        if i < 2:
            var_d = f"fasta_dna_{i+1}"
            var_r = f"fasta_rna_{i+1}"
            var_g = f"fasta_gc_{i+1}"
            code = f"""
            load "examples/gene.fasta" -> {var_d}
            transcribe {var_d} -> {var_r}
            gc {var_d} -> {var_g}
            print {var_r}
            print {var_g}
            """
        else:
            seq = _gen_codon_seq(rng, rng.choice([3, 4, 5, 6]), start=True, stop=(i % 2 == 0))
            code = f"""
            sequence dna_t{i+1} = "{seq}"
            transcribe dna_t{i+1} -> rna_t{i+1}
            gc dna_t{i+1} -> gc_t{i+1}
            print rna_t{i+1}
            print gc_t{i+1}
            """
        add_prog("transcription_gc", code)

    # 2. 50 reverse complement + GC
    for i in range(50):
        seq = _gen_codon_seq(rng, rng.choice([3, 4, 5, 6]), start=(i % 2 == 0), stop=False)
        code = f"""
        sequence dna_rc{i+1} = "{seq}"
        complement dna_rc{i+1} -> comp_rc{i+1}
        reverse comp_rc{i+1} -> revcomp_rc{i+1}
        gc revcomp_rc{i+1} -> gc_rc{i+1}
        print revcomp_rc{i+1}
        print gc_rc{i+1}
        """
        add_prog("reverse_complement_gc", code)

    # 3. 50 complete CDS translation (25 DNA, 25 RNA)
    for i in range(50):
        is_rna = i >= 25
        seq = _gen_codon_seq(rng, rng.choice([4, 5, 6, 7]), start=True, stop=True, is_rna=is_rna)
        code = f"""
        sequence cds_{i+1} = "{seq}"
        translate cds_{i+1} -> prot_{i+1}
        print prot_{i+1}
        """
        add_prog("cds_translation", code)

    # 4. 40 multi-step pipelines (20 transcribe->translate; 20 complement->reverse->translate)
    for i in range(40):
        seq = _gen_codon_seq(rng, rng.choice([4, 5, 6]), start=True, stop=True)
        if i < 20:
            code = f"""
            sequence pipe_a{i+1} = "{seq}"
            transcribe pipe_a{i+1} -> mrna_a{i+1}
            translate mrna_a{i+1} -> prot_a{i+1}
            gc pipe_a{i+1} -> gc_a{i+1}
            print prot_a{i+1}
            print gc_a{i+1}
            """
        else:
            code = f"""
            sequence pipe_b{i+1} = "{seq}"
            complement pipe_b{i+1} -> comp_b{i+1}
            reverse comp_b{i+1} -> rc_b{i+1}
            translate rc_b{i+1} -> prot_b{i+1}
            print prot_b{i+1}
            """
        add_prog("multi_step_pipeline", code)

    # 5. 20 translations without start codon (valid under G2)
    for i in range(20):
        is_rna = i % 2 == 1
        seq = _gen_codon_seq(rng, rng.choice([4, 5, 6]), start=False, stop=True, is_rna=is_rna)
        code = f"""
        sequence nostart_{i+1} = "{seq}"
        translate nostart_{i+1} -> prot_ns{i+1}
        print prot_ns{i+1}
        """
        add_prog("no_start_codon", code)

    # 6. 20 translations without terminal stop codon (valid under G2)
    for i in range(20):
        is_rna = i % 2 == 1
        seq = _gen_codon_seq(rng, rng.choice([4, 5, 6]), start=True, stop=False, is_rna=is_rna)
        code = f"""
        sequence nostop_{i+1} = "{seq}"
        translate nostop_{i+1} -> prot_nst{i+1}
        print prot_nst{i+1}
        """
        add_prog("no_stop_codon", code)

    assert len(programs) == 220, f"Expected 220 programs, got {len(programs)}"
    return programs


# =====================================================================
# 2. Direct-AST Lowering Path (Bypassing ir.py completely)
# =====================================================================

def ast_direct_to_python(ast: List[Any], symbol_table: Optional[SymbolTable] = None) -> str:
    """
    Directly lower BioScript AST nodes into executable Python source,
    completely bypassing ir.py (IRGenerator / IRInstruction).
    Covers all 8 BioScript statement types.
    """
    _ = symbol_table  # available to direct AST lowering when needed
    lines: List[str] = [
        "import sys",
        "import os",
        "",
        "sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))",
        "",
        "from runtime.bioscript_runtime import *",
        "",
    ]

    for node in ast:
        nt = node.type
        if nt == "sequence":
            lines.append(f'{node.name} = create_sequence("{node.value}")')
        elif nt == "load":
            lines.append(f'{node.target} = load_fasta("{node.filename}")')
        elif nt == "transcribe":
            lines.append(f"{node.target} = transcribe({node.source})")
        elif nt == "translate":
            lines.append(f"{node.target} = translate({node.source})")
        elif nt == "reverse":
            lines.append(f"{node.target} = reverse({node.source})")
        elif nt == "complement":
            lines.append(f"{node.target} = complement({node.source})")
        elif nt == "gc":
            lines.append(f"{node.target} = gc_content({node.source})")
        elif nt == "print":
            lines.append(f'print("{node.value} =", {node.value})')
        else:
            raise ValueError(f"Unsupported AST node type in direct Python lowering: {nt}")

    return "\n".join(lines)


def ast_direct_to_ot2(
    ast: List[Any],
    symbol_table: Optional[SymbolTable],
    deck_manager: DeckManager,
    mislower_reverse_as_complement: bool = False,
) -> Tuple[Dict[str, Any], str]:
    """
    Directly lower BioScript AST nodes into physical liquid-handling protocol JSON
    and Opentrons OT-2 Python script, completely bypassing ir.py.
    Covers all 8 BioScript statement types.
    """
    _ = symbol_table
    steps: List[Dict[str, Any]] = []

    def add_step(op: str, **kwargs: Any) -> None:
        steps.append({"step": len(steps) + 1, "operation": op, **kwargs})

    def emit_complement_steps(source_var: str, target_var: str) -> None:
        src_well = deck_manager.get_well(source_var)
        dest_well = deck_manager.allocate_well(target_var, bio_type="DNA")
        tip1 = deck_manager.next_tip()
        add_step("PICK_UP_TIP", tip_slot=3, tip_well=tip1)
        add_step(
            "TRANSFER",
            source_slot=1,
            source_well=src_well,
            target_slot=1,
            target_well=dest_well,
            volume_ul=10.0,
            description=f"Aliquot 10 uL template '{source_var}' to Well {dest_well} for complement synthesis",
        )
        add_step("DROP_TIP", waste_slot=12)

        tip2 = deck_manager.next_tip()
        pcr_info = deck_manager.reagents["pcr_extension_mix"]
        add_step("PICK_UP_TIP", tip_slot=3, tip_well=tip2)
        add_step(
            "TRANSFER",
            source_slot=pcr_info["slot"],
            source_well=pcr_info["well"],
            target_slot=1,
            target_well=dest_well,
            volume_ul=15.0,
            description=f"Add 15 uL PCR Extension Mix from Tube {pcr_info['well']} to Well {dest_well}",
        )
        add_step(
            "MIX",
            target_slot=1,
            target_well=dest_well,
            volume_ul=18.0,
            repetitions=3,
            description=f"Mix extension reaction in Well {dest_well}",
        )
        add_step("DROP_TIP", waste_slot=12)
        add_step(
            "THERMOCYCLE",
            module_slot=7,
            cycles=[
                {"temperature_c": 95.0, "duration_s": 30, "step": "denature"},
                {"temperature_c": 55.0, "duration_s": 30, "step": "anneal"},
                {"temperature_c": 72.0, "duration_s": 60, "step": "extend"},
            ],
            total_cycles=30,
            description=f"Run 30-cycle PCR extension protocol to synthesize antiparallel complement '{target_var}'",
        )
        deck_manager.well_metadata[dest_well]["current_volume_ul"] = 25.0

    for node in ast:
        nt = node.type
        if nt == "sequence":
            well = deck_manager.allocate_well(node.name, bio_type="DNA", sequence=node.value)
            deck_manager.well_metadata[well]["current_volume_ul"] = 20.0
            add_step(
                "ALIQUOT_STOCK",
                target_slot=1,
                target_well=well,
                variable=node.name,
                volume_ul=20.0,
                description=f"Aliquot 20 uL of synthesized template '{node.name}' ({len(node.value)} bp) into Well {well}",
            )
        elif nt == "load":
            well = deck_manager.allocate_well(node.target, bio_type="DNA")
            deck_manager.well_metadata[well]["current_volume_ul"] = 25.0
            tip = deck_manager.next_tip()
            add_step("PICK_UP_TIP", tip_slot=3, tip_well=tip)
            add_step(
                "TRANSFER",
                source_slot=2,
                source_well=deck_manager.reagents["storage_fasta_rack"]["well"],
                target_slot=1,
                target_well=well,
                volume_ul=25.0,
                description=f"Transfer 25 uL stock template '{node.filename}' to Well {well} ('{node.target}')",
            )
            add_step("DROP_TIP", waste_slot=12)
        elif nt == "transcribe":
            src_well = deck_manager.get_well(node.source)
            dest_well = deck_manager.allocate_well(node.target, bio_type="RNA")
            tip1 = deck_manager.next_tip()
            add_step("PICK_UP_TIP", tip_slot=3, tip_well=tip1)
            add_step(
                "TRANSFER",
                source_slot=1,
                source_well=src_well,
                target_slot=1,
                target_well=dest_well,
                volume_ul=10.0,
                description=f"Transfer 10 uL DNA template '{node.source}' (Well {src_well}) to transcription Well {dest_well}",
            )
            add_step("DROP_TIP", waste_slot=12)
            tip2 = deck_manager.next_tip()
            mm_info = deck_manager.reagents["transcription_master_mix"]
            add_step("PICK_UP_TIP", tip_slot=3, tip_well=tip2)
            add_step(
                "TRANSFER",
                source_slot=mm_info["slot"],
                source_well=mm_info["well"],
                target_slot=1,
                target_well=dest_well,
                volume_ul=15.0,
                description=f"Add 15 uL Transcription Master Mix (T7 pol, rNTPs) from Tube {mm_info['well']} to Well {dest_well}",
            )
            add_step(
                "MIX",
                target_slot=1,
                target_well=dest_well,
                volume_ul=20.0,
                repetitions=3,
                description=f"Mix transcription reaction in Well {dest_well} (3 cycles x 20 uL)",
            )
            add_step("DROP_TIP", waste_slot=12)
            add_step(
                "INCUBATE",
                module_slot=7,
                temperature_c=37.0,
                duration_seconds=7200,
                description=f"Incubate reaction plate at 37°C for 2 hours for in-vitro transcription of '{node.target}'",
            )
            deck_manager.well_metadata[dest_well]["current_volume_ul"] = 25.0
        elif nt == "translate":
            src_well = deck_manager.get_well(node.source)
            dest_well = deck_manager.allocate_well(node.target, bio_type="PROTEIN")
            tip1 = deck_manager.next_tip()
            add_step("PICK_UP_TIP", tip_slot=3, tip_well=tip1)
            add_step(
                "TRANSFER",
                source_slot=1,
                source_well=src_well,
                target_slot=1,
                target_well=dest_well,
                volume_ul=10.0,
                description=f"Transfer 10 uL transcript '{node.source}' (Well {src_well}) to protein synthesis Well {dest_well}",
            )
            add_step("DROP_TIP", waste_slot=12)
            tip2 = deck_manager.next_tip()
            extract_info = deck_manager.reagents["translation_extract_mix"]
            add_step("PICK_UP_TIP", tip_slot=3, tip_well=tip2)
            add_step(
                "TRANSFER",
                source_slot=extract_info["slot"],
                source_well=extract_info["well"],
                target_slot=1,
                target_well=dest_well,
                volume_ul=20.0,
                description=f"Add 20 uL Cell-Free Protein Translation Extract from Tube {extract_info['well']} to Well {dest_well}",
            )
            add_step(
                "MIX",
                target_slot=1,
                target_well=dest_well,
                volume_ul=22.0,
                repetitions=5,
                description=f"Mix cell-free translation reaction in Well {dest_well} (5 cycles x 22 uL)",
            )
            add_step("DROP_TIP", waste_slot=12)
            add_step(
                "INCUBATE",
                module_slot=7,
                temperature_c=30.0,
                duration_seconds=14400,
                description=f"Incubate reaction plate at 30°C for 4 hours for polypeptide synthesis of '{node.target}'",
            )
            deck_manager.well_metadata[dest_well]["current_volume_ul"] = 30.0
        elif nt == "reverse":
            if mislower_reverse_as_complement:
                emit_complement_steps(node.source, node.target)
            else:
                src_well = deck_manager.get_well(node.source)
                dest_well = deck_manager.allocate_well(node.target, bio_type="DNA")
                tip = deck_manager.next_tip()
                add_step("PICK_UP_TIP", tip_slot=3, tip_well=tip)
                add_step(
                    "TRANSFER",
                    source_slot=1,
                    source_well=src_well,
                    target_slot=1,
                    target_well=dest_well,
                    volume_ul=10.0,
                    description=f"Transfer 10 uL sample '{node.source}' (Well {src_well}) for reverse strand generation into Well {dest_well}",
                )
                add_step("DROP_TIP", waste_slot=12)
        elif nt == "complement":
            emit_complement_steps(node.source, node.target)
        elif nt == "gc":
            src_well = deck_manager.get_well(node.source)
            deck_manager.allocate_well(node.target, bio_type="FLOAT")
            tip = deck_manager.next_tip()
            add_step("PICK_UP_TIP", tip_slot=3, tip_well=tip)
            add_step(
                "TRANSFER",
                source_slot=1,
                source_well=src_well,
                target_slot=4,
                target_well=src_well,
                volume_ul=5.0,
                description=f"Transfer 5 uL aliquot of '{node.source}' to Optical Plate (Slot 4: Well {src_well})",
            )
            water_info = deck_manager.reagents["nuclease_free_water"]
            add_step(
                "TRANSFER",
                source_slot=water_info["slot"],
                source_well=water_info["well"],
                target_slot=4,
                target_well=src_well,
                volume_ul=45.0,
                description="Add 45 uL nuclease-free diluent to optical measurement well",
            )
            add_step(
                "MIX",
                target_slot=4,
                target_well=src_well,
                volume_ul=30.0,
                repetitions=3,
                description="Mix sample and diluent for optical measurement",
            )
            add_step("DROP_TIP", waste_slot=12)
            add_step(
                "OPTICAL_READ",
                plate_slot=4,
                well=src_well,
                measurement="absorbance_260nm_and_thermal_melt",
                result_variable=node.target,
                description=f"Perform UV absorbance (A260) and thermal melting assay to measure GC content for '{node.target}'",
            )
        elif nt == "print":
            well = deck_manager.get_well(node.value)
            meta = deck_manager.well_metadata.get(well, {})
            bio_type = meta.get("bio_type", "UNKNOWN")
            add_step(
                "MEASURE_AND_LOG",
                plate_slot=1,
                well=well,
                variable=node.value,
                bio_type=bio_type,
                description=f"Measure and archive sample '{node.value}' ({bio_type}) in Well {well} to LIMS",
            )
        else:
            raise ValueError(f"Unsupported AST node type in direct OT-2 lowering: {nt}")

    protocol = {
        "schema_version": "1.0-bioscript-physical",
        "protocol_name": "BioScript Automated Lab Protocol",
        "description": "Physical robotic liquid-handling protocol generated by Direct-AST OT-2 Lowering",
        "deck_layout": deck_manager.deck_slots,
        "reagents_reservoir": deck_manager.reagents,
        "reaction_plate_map": deck_manager.well_metadata,
        "total_physical_steps": len(steps),
        "steps": steps,
    }

    script_lines = [
        "from opentrons import protocol_api",
        "metadata = {'protocolName': 'BioScript Direct-AST OT-2', 'apiLevel': '2.14'}",
        "def run(protocol: protocol_api.ProtocolContext):",
        "    reaction_plate = protocol.load_labware('corning_96_wellplate_360ul_flat', 1)",
        "    reagent_rack   = protocol.load_labware('opentrons_24_tuberack_generic_2ml_screwcap', 2)",
        "    tip_rack       = protocol.load_labware('opentrons_96_tiprack_300ul', 3)",
        "    optical_plate  = protocol.load_labware('corning_96_wellplate_360ul_flat', 4)",
        "    thermocycler   = protocol.load_module('thermocyclerModuleV1')",
        "    p300           = protocol.load_instrument('p300_single_gen2', 'left', tip_racks=[tip_rack])",
    ]
    for step in steps:
        op = step["operation"]
        if op == "PICK_UP_TIP":
            script_lines.append("    p300.pick_up_tip()")
        elif op == "DROP_TIP":
            script_lines.append("    p300.drop_tip()")
        elif op == "TRANSFER":
            s_ref = "reaction_plate" if step["source_slot"] == 1 else ("reagent_rack" if step["source_slot"] == 2 else "optical_plate")
            t_ref = "reaction_plate" if step["target_slot"] == 1 else ("reagent_rack" if step["target_slot"] == 2 else "optical_plate")
            script_lines.append(f"    p300.aspirate({step['volume_ul']}, {s_ref}['{step['source_well']}'])")
            script_lines.append(f"    p300.dispense({step['volume_ul']}, {t_ref}['{step['target_well']}'])")
        elif op == "MIX":
            p_ref = "reaction_plate" if step.get("target_slot", 1) == 1 else "optical_plate"
            script_lines.append(f"    p300.mix({step['repetitions']}, {step['volume_ul']}, {p_ref}['{step['target_well']}'])")
        elif op == "INCUBATE":
            script_lines.append(f"    thermocycler.set_block_temperature({step['temperature_c']})")
            script_lines.append(f"    protocol.delay(seconds={step['duration_seconds']})")
        elif op == "THERMOCYCLE":
            script_lines.append(f"    thermocycler.execute_profile(steps={step['cycles']!r}, repetitions={step['total_cycles']})")
        elif op in ("OPTICAL_READ", "MEASURE_AND_LOG"):
            script_lines.append(f"    protocol.comment({step.get('description', op)!r})")
    ot_script = "\n".join(script_lines)
    return protocol, ot_script


# =====================================================================
# 3. Execution, Symbolic OT-2 Well Model, Rosalind Oracle & Deck Checks
# =====================================================================

def execute_python_code(py_code: str) -> Tuple[Dict[str, Any], str]:
    """Execute generated Python code and return (namespace_vars, stdout_str)."""
    buf = io.StringIO()
    orig_path = list(sys.path)
    ns: Dict[str, Any] = {
        "__name__": "__main__",
        "__file__": os.path.join(BIOSCRIPT_DIR, "generated", "ablation_tmp.py"),
    }
    with contextlib.redirect_stdout(buf):
        try:
            exec(compile(py_code, "ablation_generated.py", "exec"), ns)
        finally:
            sys.path[:] = orig_path
    return ns, buf.getvalue().strip()


def simulate_symbolic_ot2_well_model(protocol: Dict[str, Any], ast: List[Any]) -> Dict[str, Any]:
    """
    Symbolic OT-2 well model: walks physical robotic steps, tracks tip state,
    well liquid volumes, variable-to-well mapping, and simulates the physical
    biological operations implied by each robotic step sequence.
    """
    well_to_var: Dict[str, str] = {}
    for well, meta in protocol.get("reaction_plate_map", {}).items():
        well_to_var[well] = meta["variable"]

    # Map declared sequences / fasta from AST input specs
    well_values: Dict[Tuple[int, str], Any] = {}
    well_volumes: Dict[Tuple[int, str], float] = {}
    well_ops_history: Dict[str, List[str]] = {}
    logged_readouts: List[Tuple[str, str]] = []
    op_sequence: List[str] = []
    deck_violations: List[str] = []
    tip_mounted = False

    steps = protocol.get("steps", [])
    i = 0
    while i < len(steps):
        st = steps[i]
        op = st["operation"]

        if op == "ALIQUOT_STOCK":
            slot = st["target_slot"]
            well = st["target_well"]
            var = st["variable"]
            vol = float(st["volume_ul"])
            # Find sequence literal from AST
            seq_val = next((n.value for n in ast if n.type == "sequence" and n.name == var), "")
            well_values[(slot, well)] = bio_rt.create_sequence(seq_val)
            well_volumes[(slot, well)] = well_volumes.get((slot, well), 0.0) + vol
            well_ops_history.setdefault(var, []).append("ALIQUOT_STOCK")
            op_sequence.append(f"DECLARE:{var}")
            if vol <= 0 or vol > 360.0:
                deck_violations.append(f"Invalid aliquot volume {vol} in {well}")
            i += 1
            continue

        if op == "PICK_UP_TIP":
            if tip_mounted:
                deck_violations.append(f"Step {st['step']}: double tip pickup")
            tip_mounted = True
            i += 1
            continue

        if op == "DROP_TIP":
            if not tip_mounted:
                deck_violations.append(f"Step {st['step']}: drop tip when none mounted")
            tip_mounted = False
            i += 1
            continue

        if op == "TRANSFER":
            if not tip_mounted:
                deck_violations.append(f"Step {st['step']}: transfer without tip")
            s_slot, s_well = st["source_slot"], st["source_well"]
            t_slot, t_well = st["target_slot"], st["target_well"]
            vol = float(st["volume_ul"])

            if s_slot == 2 and s_well == "B1" and t_slot == 1:
                # FASTA stock load from rack B1 -> reaction well
                var = well_to_var.get(t_well, t_well)
                fname = next((n.filename for n in ast if n.type == "load" and n.target == var), "examples/gene.fasta")
                well_values[(t_slot, t_well)] = bio_rt.load_fasta(fname)
                well_volumes[(t_slot, t_well)] = well_volumes.get((t_slot, t_well), 0.0) + vol
                well_ops_history.setdefault(var, []).append("LOAD_FASTA")
                op_sequence.append(f"LOAD:{var}")
                i += 1
                continue

            if s_slot == 1 and t_slot == 1:
                src_seq = well_values.get((s_slot, s_well))
                tgt_var = well_to_var.get(t_well, t_well)
                # Scan forward within the current operation block (stop at next plate-1/4 transfer, aliquot, optical read, or log)
                block_ops = []
                inc_temp: Optional[float] = None
                for j in range(i + 1, len(steps)):
                    nxt = steps[j]
                    nop = nxt["operation"]
                    if nop in ("ALIQUOT_STOCK", "OPTICAL_READ", "MEASURE_AND_LOG"):
                        break
                    if nop == "TRANSFER" and nxt["source_slot"] in (1, 2) and nxt.get("source_well") == "B1":
                        break
                    if nop == "TRANSFER" and nxt["source_slot"] == 1:
                        break
                    block_ops.append(nop)
                    if nop == "INCUBATE":
                        inc_temp = float(nxt["temperature_c"])
                        break
                    if nop == "THERMOCYCLE":
                        break

                if "THERMOCYCLE" in block_ops:
                    well_values[(t_slot, t_well)] = bio_rt.complement(src_seq)
                    well_ops_history.setdefault(tgt_var, []).append("COMPLEMENT")
                    op_sequence.append(f"COMPLEMENT:{tgt_var}")
                elif "INCUBATE" in block_ops and inc_temp is not None:
                    if abs(inc_temp - 37.0) < 1.0:
                        well_values[(t_slot, t_well)] = bio_rt.transcribe(src_seq)
                        well_ops_history.setdefault(tgt_var, []).append("TRANSCRIBE")
                        op_sequence.append(f"TRANSCRIBE:{tgt_var}")
                    elif abs(inc_temp - 30.0) < 1.0:
                        well_values[(t_slot, t_well)] = bio_rt.translate(src_seq)
                        well_ops_history.setdefault(tgt_var, []).append("TRANSLATE")
                        op_sequence.append(f"TRANSLATE:{tgt_var}")
                    else:
                        deck_violations.append(f"Unexpected incubate temperature {inc_temp} C")
                else:
                    well_values[(t_slot, t_well)] = bio_rt.reverse(src_seq)
                    well_ops_history.setdefault(tgt_var, []).append("REVERSE")
                    op_sequence.append(f"REVERSE:{tgt_var}")

                well_volumes[(t_slot, t_well)] = well_volumes.get((t_slot, t_well), 0.0) + vol
                i += 1
                continue

            if s_slot == 1 and t_slot == 4:
                # Optical transfer for GC
                well_values[(t_slot, t_well)] = well_values.get((s_slot, s_well))
                well_volumes[(t_slot, t_well)] = well_volumes.get((t_slot, t_well), 0.0) + vol
                i += 1
                continue

            if s_slot == 2 and t_slot in (1, 4):
                well_volumes[(t_slot, t_well)] = well_volumes.get((t_slot, t_well), 0.0) + vol
                i += 1
                continue

        if op == "MIX":
            if not tip_mounted:
                deck_violations.append(f"Step {st['step']}: mix without tip")
            i += 1
            continue

        if op == "INCUBATE":
            temp = float(st["temperature_c"])
            if not (4.0 <= temp <= 99.0) or st["duration_seconds"] <= 0:
                deck_violations.append(f"Step {st['step']}: invalid incubate params")
            i += 1
            continue

        if op == "THERMOCYCLE":
            if st.get("total_cycles", 0) <= 0:
                deck_violations.append(f"Step {st['step']}: invalid thermocycle")
            i += 1
            continue

        if op == "OPTICAL_READ":
            res_var = st["result_variable"]
            well = st["well"]
            seq_val = well_values.get((4, well))
            gc_val = bio_rt.gc_content(seq_val)
            # Store gc result in reaction plate map well for this float var
            res_well = next((w for w, v in well_to_var.items() if v == res_var), None)
            if res_well:
                well_values[(1, res_well)] = gc_val
            well_ops_history.setdefault(res_var, []).append("GC")
            op_sequence.append(f"GC:{res_var}")
            i += 1
            continue

        if op == "MEASURE_AND_LOG":
            var = st["variable"]
            well = st["well"]
            val = well_values.get((1, well))
            logged_readouts.append((var, f"{var} = {val}"))
            op_sequence.append(f"PRINT:{var}")
            i += 1
            continue

        deck_violations.append(f"Unhandled step op: {op}")
        i += 1

    if tip_mounted:
        deck_violations.append("Tip left mounted at end of protocol")

    # Check reaction plate well uniqueness & capacity
    seen_wells = set()
    for w, meta in protocol.get("reaction_plate_map", {}).items():
        if w in seen_wells:
            deck_violations.append(f"Duplicate well allocation {w}")
        seen_wells.add(w)
        if meta.get("current_volume_ul", 0.0) > meta.get("max_volume_ul", 200.0):
            deck_violations.append(f"Well {w} exceeds max capacity")

    return {
        "printed_output": "\n".join(line for _, line in logged_readouts),
        "op_sequence": op_sequence,
        "well_to_var": well_to_var,
        "deck_violations": deck_violations,
    }


# Independent Rosalind Reference Biological Oracle (pure Python, independent of Biopython)
CODON_TABLE = {
    "TTT": "F", "TTC": "F", "TTA": "L", "TTG": "L",
    "CTT": "L", "CTC": "L", "CTA": "L", "CTG": "L",
    "ATT": "I", "ATC": "I", "ATA": "I", "ATG": "M",
    "GTT": "V", "GTC": "V", "GTA": "V", "GTG": "V",
    "TCT": "S", "TCC": "S", "TCA": "S", "TCG": "S",
    "CCT": "P", "CCC": "P", "CCA": "P", "CCG": "P",
    "ACT": "T", "ACC": "T", "ACA": "T", "ACG": "T",
    "GCT": "A", "GCC": "A", "GCA": "A", "GCG": "A",
    "TAT": "Y", "TAC": "Y", "TAA": "*", "TAG": "*",
    "CAT": "H", "CAC": "H", "CAA": "Q", "CAG": "Q",
    "AAT": "N", "AAC": "N", "AAA": "K", "AAG": "K",
    "GAT": "D", "GAC": "D", "GAA": "E", "GAG": "E",
    "TGT": "C", "TGC": "C", "TGA": "*", "TGG": "W",
    "CGT": "R", "CGC": "R", "CGA": "R", "CGG": "R",
    "AGT": "S", "AGC": "S", "AGA": "R", "AGG": "R",
    "GGT": "G", "GGC": "G", "GGA": "G", "GGG": "G",
}
DNA_COMP = str.maketrans("ACGT", "TGCA")
RNA_COMP = str.maketrans("ACGU", "UGCA")


def rosalind_eval_ast(ast: List[Any]) -> str:
    """Independent Rosalind reference interpreter for BioScript AST."""
    env: Dict[str, Any] = {}
    prints: List[str] = []
    for node in ast:
        nt = node.type
        if nt == "sequence":
            env[node.name] = node.value.upper()
        elif nt == "load":
            with open(node.filename, "r", encoding="utf-8") as f:
                seq_lines = [ln.strip() for ln in f if ln.strip() and not ln.startswith(">")]
            env[node.target] = "".join(seq_lines).upper()
        elif nt == "transcribe":
            env[node.target] = env[node.source].replace("T", "U")
        elif nt == "reverse":
            env[node.target] = env[node.source][::-1]
        elif nt == "complement":
            s = env[node.source]
            env[node.target] = s.translate(RNA_COMP if "U" in s else DNA_COMP)
        elif nt == "translate":
            s = env[node.source].replace("U", "T")
            n_full = len(s) - (len(s) % 3)
            env[node.target] = "".join(CODON_TABLE[s[i:i+3]] for i in range(0, n_full, 3))
        elif nt == "gc":
            s = env[node.source]
            env[node.target] = round((s.count("G") + s.count("C")) * 100.0 / len(s), 2) if s else 0.0
        elif nt == "print":
            prints.append(f"{node.value} = {env[node.value]}")
    return "\n".join(prints)


def _expected_op_sequence(ast: List[Any]) -> List[str]:
    ops = []
    for n in ast:
        if n.type == "sequence":
            ops.append(f"DECLARE:{n.name}")
        elif n.type == "load":
            ops.append(f"LOAD:{n.target}")
        elif n.type == "transcribe":
            ops.append(f"TRANSCRIBE:{n.target}")
        elif n.type == "translate":
            ops.append(f"TRANSLATE:{n.target}")
        elif n.type == "reverse":
            ops.append(f"REVERSE:{n.target}")
        elif n.type == "complement":
            ops.append(f"COMPLEMENT:{n.target}")
        elif n.type == "gc":
            ops.append(f"GC:{n.target}")
        elif n.type == "print":
            ops.append(f"PRINT:{n.value}")
    return ops


# =====================================================================
# 4. Lowering Code Duplication (LOC) Counter
# =====================================================================

def _count_nonblank_noncomment_loc(func_or_cls: Any) -> int:
    src = inspect.getsource(func_or_cls)
    cnt = 0
    in_doc = False
    for line in src.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith('"""') or s.startswith("'''"):
            quote = s[:3]
            if s.count(quote) >= 2 and len(s) > 3:
                continue
            in_doc = not in_doc
            continue
        if in_doc:
            continue
        if s.startswith("#"):
            continue
        cnt += 1
    return cnt


def measure_lowering_loc() -> Dict[str, Any]:
    """Count non-blank, non-comment LOC of lowering/dispatch logic in Shared-IR vs Direct-AST."""
    # Shared-IR core IR lowering (ir.py): IRGenerator lowering methods
    ir_methods = [
        IRGenerator.generate,
        IRGenerator.visit_sequence,
        IRGenerator.visit_transcribe,
        IRGenerator.visit_translate,
        IRGenerator.visit_reverse,
        IRGenerator.visit_complement,
        IRGenerator.visit_gc,
        IRGenerator.visit_load,
        IRGenerator.visit_print,
    ]
    ir_loc = sum(_count_nonblank_noncomment_loc(m) for m in ir_methods)

    # CodeGenerator lowering methods (codegen.py)
    cg_methods = [
        CodeGenerator.generate,
        CodeGenerator.visit_sequence,
        CodeGenerator.visit_transcribe,
        CodeGenerator.visit_translate,
        CodeGenerator.visit_reverse,
        CodeGenerator.visit_complement,
        CodeGenerator.visit_gc,
        CodeGenerator.visit_load,
        CodeGenerator.visit_print,
    ]
    codegen_loc = sum(_count_nonblank_noncomment_loc(m) for m in cg_methods)

    # LabCodeGenerator lowering methods (lab_codegen.py)
    lab_methods = [
        LabCodeGenerator.generate,
        LabCodeGenerator.visit_sequence,
        LabCodeGenerator.visit_load,
        LabCodeGenerator.visit_transcribe,
        LabCodeGenerator.visit_translate,
        LabCodeGenerator.visit_reverse,
        LabCodeGenerator.visit_complement,
        LabCodeGenerator.visit_gc,
        LabCodeGenerator.visit_print,
        LabCodeGenerator.generate_opentrons_script,
    ]
    lab_loc = sum(_count_nonblank_noncomment_loc(m) for m in lab_methods)

    # Direct-AST lowering LOC (both backends independently duplicate AST statement dispatch)
    direct_py_loc = _count_nonblank_noncomment_loc(ast_direct_to_python)
    direct_ot2_loc = _count_nonblank_noncomment_loc(ast_direct_to_ot2)

    return {
        "shared_ir_components": {
            "ir_generator_loc": ir_loc,
            "python_codegen_loc": codegen_loc,
            "lab_codegen_loc": lab_loc,
            "total_loc": ir_loc + codegen_loc + lab_loc,
            "single_ast_decoder_loc": ir_loc,
        },
        "direct_ast_components": {
            "ast_direct_to_python_loc": direct_py_loc,
            "ast_direct_to_ot2_loc": direct_ot2_loc,
            "total_loc": direct_py_loc + direct_ot2_loc,
            "duplicated_ast_decoders": 2,
        },
    }


# =====================================================================
# 5. Mutation Analysis (7 Seeded Defects across 4 Detection Channels)
# =====================================================================

def run_4_channel_check(
    program_code: str,
    analyzer_cls: Any = SemanticAnalyzer,
    py_lower_fn: Callable[..., str] = ast_direct_to_python,
    ot2_lower_fn: Callable[..., Tuple[Dict[str, Any], str]] = ast_direct_to_ot2,
    runtime_overrides: Optional[Dict[str, Any]] = None,
    negative_invariant_probe: Optional[str] = None,
) -> Dict[str, bool]:
    """
    Evaluate a program (and optional negative biological invariant probe) across
    the 4 independent detection channels:
      1. py_vs_protocol: Python output/ops vs Symbolic OT-2 well model ops/output
      2. analyzer_vs_backend: SemanticAnalyzer invariants & symbol table vs backend behavior
      3. rosalind: Independent Rosalind biological oracle vs Python output
      4. deck_manager: OT-2 physical protocol / DeckManager structural constraints
    """
    ast = parser.parse(program_code)
    st = analyzer_cls().analyze(ast)

    py_code = py_lower_fn(ast, st)
    protocol, _ = ot2_lower_fn(ast, st, DeckManager())

    # Apply temporary runtime overrides safely if testing runtime/codegen mutations
    saved_rt: Dict[str, Any] = {}
    if runtime_overrides:
        for attr, fn in runtime_overrides.items():
            saved_rt[attr] = getattr(bio_rt, attr)
            setattr(bio_rt, attr, fn)

    try:
        _, py_out = execute_python_code(py_code)
        sym_ot2 = simulate_symbolic_ot2_well_model(protocol, ast)
    finally:
        for attr, orig_fn in saved_rt.items():
            setattr(bio_rt, attr, orig_fn)

    rosalind_out = rosalind_eval_ast(ast)

    # Channel 1: Python vs. protocol (op sequence & printed outputs must agree)
    py_vs_protocol = (
        py_out != sym_ot2["printed_output"]
        or sym_ot2["op_sequence"] != _expected_op_sequence(ast)
    )

    # Channel 2: Analyzer vs. backend
    analyzer_vs_backend = False
    if negative_invariant_probe is not None:
        probe_ast = parser.parse(negative_invariant_probe)
        try:
            analyzer_cls().analyze(probe_ast)
            # Mutant analyzer FAILED to reject an illegal biological program!
            analyzer_vs_backend = True
        except BiologicalTypeError:
            analyzer_vs_backend = False
    else:
        # Also verify symbol-table types/lengths match Python runtime output lines
        for line in py_out.splitlines():
            if " = " in line:
                vname, vval = line.split(" = ", 1)
                meta = st.lookup(vname.strip())
                if meta:
                    if meta["bio_type"] == BioType.RNA and "T" in vval.upper():
                        analyzer_vs_backend = True
                    if meta["bio_type"] == BioType.DNA and "U" in vval.upper():
                        analyzer_vs_backend = True

    # Channel 3: Rosalind reference biological oracle
    rosalind_detected = py_out != rosalind_out

    # Channel 4: Deck manager & physical protocol constraints
    deck_detected = len(sym_ot2["deck_violations"]) > 0

    return {
        "py_vs_protocol": py_vs_protocol,
        "analyzer_vs_backend": analyzer_vs_backend,
        "rosalind": rosalind_detected,
        "deck_manager": deck_detected,
    }


def run_mutation_analysis() -> List[Dict[str, Any]]:
    """Run 6 core defects + 1 AST-decoding divergence defect across all 4 detection channels."""
    results: List[Dict[str, Any]] = []

    # Mutant 1: Transcription fails to replace T with U
    m1_code = 'sequence d = "ATGCGTACC"\ntranscribe d -> r\nprint r'
    m1_det = run_4_channel_check(
        m1_code,
        runtime_overrides={"transcribe": lambda s: s},
    )
    results.append({
        "mutant_id": "M1",
        "name": "Transcription identity defect (T not converted to U)",
        "architecture_scope": "Both (runtime/codegen)",
        "channels": m1_det,
        "detected": any(m1_det.values()),
    })

    # Mutant 2: Complement base-pairing corruption (A->G instead of A<->T)
    m2_code = 'sequence d = "ATGCGTACC"\ncomplement d -> c\nreverse c -> rc\nprint rc'
    m2_det = run_4_channel_check(
        m2_code,
        runtime_overrides={"complement": lambda s: bio_rt.Seq(str(s).replace("A", "G"))},
    )
    results.append({
        "mutant_id": "M2",
        "name": "Complement base-pairing defect (non-Watson-Crick mapping)",
        "architecture_scope": "Both (runtime/codegen)",
        "channels": m2_det,
        "detected": any(m2_det.values()),
    })

    # Mutant 3: GC content calculation counts A+T instead of G+C
    m3_code = 'sequence d = "ATGGCCCCC"\ngc d -> g\nprint g'
    m3_det = run_4_channel_check(
        m3_code,
        runtime_overrides={
            "gc_content": lambda s: round((str(s).count("A") + str(s).count("T")) * 100.0 / len(str(s)), 2)
        },
    )
    results.append({
        "mutant_id": "M3",
        "name": "GC content formula defect (measures AT% instead of GC%)",
        "architecture_scope": "Both (runtime/codegen)",
        "channels": m3_det,
        "detected": any(m3_det.values()),
    })

    # Mutant 4: Semantic strand-polarity bypass (accepts 3'->5' reversed strand translation)
    class BypassStrandAnalyzer(SemanticAnalyzer):
        def visit_translate(self, node):
            src = self.symbol_table.lookup(node.source)
            # Defect: omits src_strand == Strand.THREE_TO_FIVE check
            self.symbol_table.insert(
                node.target, "protein", bio_type=BioType.PROTEIN, strand=Strand.NA, frame="N/A",
                length=(src["length"] // 3 if src.get("length") else None),
            )

    m4_code = 'sequence d = "ATGCGTACC"\ntranslate d -> p\nprint p'
    m4_probe = 'sequence d = "ATGCGTACC"\nreverse d -> rev\ntranslate rev -> p'
    m4_det = run_4_channel_check(
        m4_code,
        analyzer_cls=BypassStrandAnalyzer,
        negative_invariant_probe=m4_probe,
    )
    results.append({
        "mutant_id": "M4",
        "name": "Strand polarity check bypassed (3'->5' translation accepted)",
        "architecture_scope": "Semantic analyzer",
        "channels": m4_det,
        "detected": any(m4_det.values()),
    })

    # Mutant 5: Reading-frame length divisibility check bypassed
    class BypassFrameAnalyzer(SemanticAnalyzer):
        def visit_translate(self, node):
            src = self.symbol_table.lookup(node.source)
            # Defect: omits len % 3 != 0 check
            self.symbol_table.insert(
                node.target, "protein", bio_type=BioType.PROTEIN, strand=Strand.NA, frame="N/A",
                length=(src["length"] // 3 if src.get("length") else None),
            )

    m5_code = 'sequence d = "ATGCGTACC"\ntranslate d -> p\nprint p'
    m5_probe = 'sequence d = "ATGCGTA"\ntranslate d -> p'
    m5_det = run_4_channel_check(
        m5_code,
        analyzer_cls=BypassFrameAnalyzer,
        negative_invariant_probe=m5_probe,
    )
    results.append({
        "mutant_id": "M5",
        "name": "Reading-frame divisibility check bypassed (7 bp accepted)",
        "architecture_scope": "Semantic analyzer",
        "channels": m5_det,
        "detected": any(m5_det.values()),
    })

    # Mutant 6: OT-2 DeckManager / tip-hygiene defect (missing DROP_TIP & duplicate well A1)
    def faulty_ot2_deck(ast, st, deck_manager):
        proto, ot_script = ast_direct_to_ot2(ast, st, deck_manager)
        mutated = copy.deepcopy(proto)
        # Drop the final DROP_TIP and corrupt well allocation on second step
        mutated["steps"] = [s for s in mutated["steps"] if s["operation"] != "DROP_TIP"]
        for idx, s in enumerate(mutated["steps"], start=1):
            s["step"] = idx
        return mutated, ot_script

    m6_code = 'sequence d = "ATGCGTACC"\ntranscribe d -> r\nprint r'
    m6_det = run_4_channel_check(m6_code, ot2_lower_fn=faulty_ot2_deck)
    results.append({
        "mutant_id": "M6",
        "name": "OT-2 tip-hygiene / deck resource defect (missing DROP_TIP)",
        "architecture_scope": "OT-2 backend / DeckManager",
        "channels": m6_det,
        "detected": any(m6_det.values()),
    })

    # Mutant 7: AST-decoding divergence defect (Direct-AST Python lowers 'reverse' properly,
    # while Direct-AST OT-2 mis-lowers 'reverse' as 'complement'; prevented by single-pass AST->IR)
    m7_code = 'sequence d = "ATGCGTACC"\ncomplement d -> c\nreverse c -> rc\nprint rc'
    m7_det = run_4_channel_check(
        m7_code,
        ot2_lower_fn=lambda ast, st, dm: ast_direct_to_ot2(ast, st, dm, mislower_reverse_as_complement=True),
    )
    results.append({
        "mutant_id": "M7",
        "name": "AST-decoding divergence (Direct-AST OT-2 mis-lowers reverse as complement)",
        "architecture_scope": "Direct-AST only (prevented by Shared-IR)",
        "channels": m7_det,
        "detected": any(m7_det.values()),
    })

    return results


# =====================================================================
# 6. Main Ablation Driver, Benchmarking, and Reporting
# =====================================================================

def p95(values_us: List[float]) -> float:
    xs = sorted(values_us)
    pos = 0.95 * (len(xs) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return xs[lo]
    return xs[lo] + (pos - lo) * (xs[hi] - xs[lo])


def main() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    suite = build_220_g2_suite(SEED)

    # 1. Compile all 220 programs and verify clean G2 compilation
    compiled = []
    cat_counts: Dict[str, int] = {}
    for item in suite:
        ast = parser.parse(item["code"])
        assert ast is not None, f"Parse failed on program {item['program_id']}"
        st = SemanticAnalyzer().analyze(ast)
        compiled.append((item, ast, st))
        cat_counts[item["category"]] = cat_counts.get(item["category"], 0) + 1

    expected_cat_counts = {
        "transcription_gc": 40,
        "reverse_complement_gc": 50,
        "cds_translation": 50,
        "multi_step_pipeline": 40,
        "no_start_codon": 20,
        "no_stop_codon": 20,
    }
    assert cat_counts == expected_cat_counts, f"Category mismatch: {cat_counts}"

    # 2. Cross-Backend & Functional Agreement (x/220)
    agree_py_shared_vs_direct = 0
    agree_ot2_shared_vs_direct = 0
    agree_shared_py_vs_ot2_sym = 0
    agree_direct_py_vs_ot2_sym = 0
    agree_rosalind_oracle = 0

    for item, ast, st in compiled:
        # Shared-IR path
        ir_gen = IRGenerator()
        ir_insts = ir_gen.generate(ast)
        assert len(ir_insts) == len(ast)

        cg = CodeGenerator()
        shared_py_code = cg.generate(ast)
        lab_gen = LabCodeGenerator()
        shared_proto = lab_gen.generate(ast)
        _ = lab_gen.generate_opentrons_script()

        # Direct-AST path
        direct_py_code = ast_direct_to_python(ast, st)
        direct_proto, _ = ast_direct_to_ot2(ast, st, DeckManager())

        _, shared_py_out = execute_python_code(shared_py_code)
        _, direct_py_out = execute_python_code(direct_py_code)
        rosalind_out = rosalind_eval_ast(ast)

        shared_sym = simulate_symbolic_ot2_well_model(shared_proto, ast)
        direct_sym = simulate_symbolic_ot2_well_model(direct_proto, ast)

        if shared_py_out == direct_py_out:
            agree_py_shared_vs_direct += 1
        if shared_proto["steps"] == direct_proto["steps"] and shared_proto["reaction_plate_map"] == direct_proto["reaction_plate_map"]:
            agree_ot2_shared_vs_direct += 1
        if (
            shared_py_out == shared_sym["printed_output"]
            and shared_sym["op_sequence"] == _expected_op_sequence(ast)
            and not shared_sym["deck_violations"]
        ):
            agree_shared_py_vs_ot2_sym += 1
        if (
            direct_py_out == direct_sym["printed_output"]
            and direct_sym["op_sequence"] == _expected_op_sequence(ast)
            and not direct_sym["deck_violations"]
        ):
            agree_direct_py_vs_ot2_sym += 1
        if shared_py_out == rosalind_out and direct_py_out == rosalind_out:
            agree_rosalind_oracle += 1

    assert agree_py_shared_vs_direct == 220
    assert agree_ot2_shared_vs_direct == 220
    assert agree_shared_py_vs_ot2_sym == 220
    assert agree_direct_py_vs_ot2_sym == 220
    assert agree_rosalind_oracle == 220

    # 3. Lowering Overhead Benchmark (3 repetitions per program using time.perf_counter_ns)
    # Warmup pass
    for _, ast, st in compiled[:10]:
        IRGenerator().generate(ast)
        CodeGenerator().generate(ast)
        lg = LabCodeGenerator()
        lg.generate(ast)
        lg.generate_opentrons_script()
        ast_direct_to_python(ast, st)
        ast_direct_to_ot2(ast, st, DeckManager())

    shared_times_us: List[float] = []
    ir_only_times_us: List[float] = []
    direct_times_us: List[float] = []

    for rep in range(3):
        for _, ast, st in compiled:
            # Shared-IR: IR gen + Python codegen + Protocol lowering
            t0 = time.perf_counter_ns()
            ir_gen = IRGenerator()
            ir_gen.generate(ast)
            t_ir = time.perf_counter_ns()
            CodeGenerator().generate(ast)
            lg = LabCodeGenerator()
            lg.generate(ast)
            lg.generate_opentrons_script()
            t1 = time.perf_counter_ns()

            shared_times_us.append((t1 - t0) / 1000.0)
            ir_only_times_us.append((t_ir - t0) / 1000.0)

            # Direct-AST: Direct Python codegen + Direct Protocol lowering
            t2 = time.perf_counter_ns()
            ast_direct_to_python(ast, st)
            ast_direct_to_ot2(ast, st, DeckManager())
            t3 = time.perf_counter_ns()

            direct_times_us.append((t3 - t2) / 1000.0)

    shared_mean = statistics.mean(shared_times_us)
    shared_p95 = p95(shared_times_us)
    ir_only_mean = statistics.mean(ir_only_times_us)
    ir_only_p95 = p95(ir_only_times_us)
    direct_mean = statistics.mean(direct_times_us)
    direct_p95 = p95(direct_times_us)

    overhead_mean_us = shared_mean - direct_mean
    overhead_p95_us = shared_p95 - direct_p95
    overhead_pct_of_shared = (ir_only_mean / shared_mean * 100.0) if shared_mean > 0 else 0.0
    overhead_pct_vs_direct = (overhead_mean_us / direct_mean * 100.0) if direct_mean > 0 else 0.0

    # 4. Lowering Code Duplication (LOC)
    loc_stats = measure_lowering_loc()

    # 5. Mutation Analysis (7 seeded defects)
    mutants = run_mutation_analysis()
    detected_count = sum(1 for m in mutants if m["detected"])
    assert detected_count == 7, f"Expected 7/7 mutants detected, got {detected_count}/7"

    summary = {
        "seed": SEED,
        "suite_size": len(suite),
        "category_counts": cat_counts,
        "cross_backend_agreement": {
            "shared_ir_python_vs_direct_python": f"{agree_py_shared_vs_direct}/220",
            "shared_ir_ot2_vs_direct_ot2": f"{agree_ot2_shared_vs_direct}/220",
            "shared_ir_python_vs_ot2_symbolic": f"{agree_shared_py_vs_ot2_sym}/220",
            "direct_ast_python_vs_ot2_symbolic": f"{agree_direct_py_vs_ot2_sym}/220",
            "rosalind_oracle_agreement": f"{agree_rosalind_oracle}/220",
        },
        "lowering_overhead_us": {
            "repetitions_per_program": 3,
            "total_measurements_per_path": len(shared_times_us),
            "shared_ir_mean_us": round(shared_mean, 3),
            "shared_ir_p95_us": round(shared_p95, 3),
            "ir_gen_only_mean_us": round(ir_only_mean, 3),
            "ir_gen_only_p95_us": round(ir_only_p95, 3),
            "direct_ast_mean_us": round(direct_mean, 3),
            "direct_ast_p95_us": round(direct_p95, 3),
            "net_overhead_mean_us": round(overhead_mean_us, 3),
            "net_overhead_p95_us": round(overhead_p95_us, 3),
            "ir_gen_share_of_shared_ir_pct": round(overhead_pct_of_shared, 2),
            "net_overhead_vs_direct_pct": round(overhead_pct_vs_direct, 2),
        },
        "lowering_loc": loc_stats,
        "mutation_analysis": {
            "total_mutants": len(mutants),
            "detected_mutants": detected_count,
            "mutants": mutants,
        },
    }

    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    # Render Markdown Summary
    lo = summary["lowering_overhead_us"]
    loc_sh = loc_stats["shared_ir_components"]
    loc_da = loc_stats["direct_ast_components"]

    md_lines = [
        "# BioScript Shared-IR vs. Direct-AST Lowering Ablation Summary\n",
        f"- **Benchmark Suite:** {len(suite)} valid G2 BioScript programs (seed `{SEED}`)",
        f"- **Category Breakdown:** " + ", ".join(f"`{k}`={v}" for k, v in cat_counts.items()) + "\n",
        "## 1. Cross-Backend & Functional Agreement\n",
        "| Comparison | Agreement |",
        "|---|---:|",
        f"| Shared-IR Python vs. Direct-AST Python | **{agree_py_shared_vs_direct}/220** |",
        f"| Shared-IR OT-2 vs. Direct-AST OT-2 | **{agree_ot2_shared_vs_direct}/220** |",
        f"| Shared-IR Python vs. Symbolic OT-2 Well Model | **{agree_shared_py_vs_ot2_sym}/220** |",
        f"| Direct-AST Python vs. Symbolic OT-2 Well Model | **{agree_direct_py_vs_ot2_sym}/220** |",
        f"| Independent Rosalind Oracle Agreement | **{agree_rosalind_oracle}/220** |\n",
        "## 2. Lowering Overhead (3 Repetitions × 220 Programs = 660 Measurements)\n",
        "| Pipeline Path | Mean (μs) | p95 (μs) |",
        "|---|---:|---:|",
        f"| Shared-IR (`IR gen + Python codegen + Protocol lowering`) | {lo['shared_ir_mean_us']:.3f} | {lo['shared_ir_p95_us']:.3f} |",
        f"| ↳ `IRGenerator` stage only (`ir.py`) | {lo['ir_gen_only_mean_us']:.3f} | {lo['ir_gen_only_p95_us']:.3f} |",
        f"| Direct-AST (`Direct Python + Direct OT-2 lowering`) | {lo['direct_ast_mean_us']:.3f} | {lo['direct_ast_p95_us']:.3f} |",
        f"| **Net Lowering Overhead (Shared-IR − Direct-AST)** | **{lo['net_overhead_mean_us']:+.3f} ({lo['net_overhead_vs_direct_pct']:+.2f}%)** | **{lo['net_overhead_p95_us']:+.3f}** |",
        f"| **IR Stage Share of Shared-IR Time** | **{lo['ir_gen_share_of_shared_ir_pct']:.2f}%** | — |\n",
        "## 3. Lowering Code Duplication (Non-Blank, Non-Comment LOC)\n",
        "| Architecture / Component | Lowering & Dispatch LOC |",
        "|---|---:|",
        f"| Shared-IR: `ir.py` (`IRGenerator` single AST decoder) | {loc_sh['ir_generator_loc']} |",
        f"| Shared-IR: `codegen.py` (Python emitter) | {loc_sh['python_codegen_loc']} |",
        f"| Shared-IR: `lab_codegen.py` (Protocol emitter) | {loc_sh['lab_codegen_loc']} |",
        f"| **Shared-IR Total** | **{loc_sh['total_loc']}** |",
        f"| Direct-AST: `ast_direct_to_python` | {loc_da['ast_direct_to_python_loc']} |",
        f"| Direct-AST: `ast_direct_to_ot2` | {loc_da['ast_direct_to_ot2_loc']} |",
        f"| **Direct-AST Total (2 independent AST decoders)** | **{loc_da['total_loc']}** |\n",
        "## 4. Mutation Analysis (7 Seeded Defects Across 4 Detection Channels)\n",
        "| ID | Seeded Defect | Scope | Py vs. Protocol | Analyzer vs. Backend | Rosalind | Deck Manager | Detected |",
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for m in mutants:
        ch = m["channels"]
        md_lines.append(
            f"| {m['mutant_id']} | {m['name']} | {m['architecture_scope']} | "
            f"{'YES' if ch['py_vs_protocol'] else 'no'} | "
            f"{'YES' if ch['analyzer_vs_backend'] else 'no'} | "
            f"{'YES' if ch['rosalind'] else 'no'} | "
            f"{'YES' if ch['deck_manager'] else 'no'} | "
            f"**{'YES' if m['detected'] else 'NO'}** |"
        )
    md_lines.append(f"\n**Total Mutants Detected:** {detected_count}/{len(mutants)}\n")

    md_text = "\n".join(md_lines)
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write(md_text)

    print(md_text)


if __name__ == "__main__":
    main()
