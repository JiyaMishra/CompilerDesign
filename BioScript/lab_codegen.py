import os
import sys
import json
from typing import List, Dict, Any, Optional

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)


class DeckManager:
    """
    Manages physical robot deck layout, labware slots, and well plate coordinates.
    Standard 96-well plate grid: Rows A-H, Columns 1-12 (A1 to H12).
    """

    def __init__(self):
        self.deck_slots = {
            1: {"name": "reaction_plate", "type": "corning_96_wellplate_360ul_flat", "desc": "Active Reaction Plate (96-well)"},
            2: {"name": "reagent_tuberack", "type": "opentrons_24_tuberack_generic_2ml_screwcap", "desc": "Master Mix & Reagent Cold Rack"},
            3: {"name": "tip_rack_300ul", "type": "opentrons_96_tiprack_300ul", "desc": "Sterile Filter Tips (300 uL)"},
            4: {"name": "optical_plate", "type": "corning_96_wellplate_360ul_flat", "desc": "UV/Fluorescence Spectrophotometer Plate"},
            7: {"name": "thermocycler", "type": "opentrons_thermocycler_module", "desc": "Automated PCR Thermocycler / Incubator"}
        }

        # Pre-allocated reagent tube rack positions in Slot 2
        self.reagents = {
            "transcription_master_mix": {"slot": 2, "well": "A1", "desc": "T7 RNA Polymerase, rNTPs, Buffer"},
            "translation_extract_mix":  {"slot": 2, "well": "A2", "desc": "Cell-Free Ribosomes, tRNAs, Amino Acids"},
            "pcr_extension_mix":        {"slot": 2, "well": "A3", "desc": "DNA Polymerase, dNTPs, Primers"},
            "nuclease_free_water":      {"slot": 2, "well": "A4", "desc": "Nuclease-Free ddH2O"},
            "sybr_optical_dye":         {"slot": 2, "well": "A5", "desc": "UV Spectrophotometry / Melting Dye"},
            "storage_fasta_rack":       {"slot": 2, "well": "B1", "desc": "Stock Bio-Sample Cold Storage Tube"}
        }

        # 96-well coordinates
        self.rows = ["A", "B", "C", "D", "E", "F", "G", "H"]
        self.cols = [str(i) for i in range(1, 13)]
        self.all_wells = [f"{r}{c}" for r in self.rows for c in self.cols]

        self.allocated_wells: Dict[str, str] = {}  # variable_name -> well (e.g. "A1")
        self.well_metadata: Dict[str, Dict[str, Any]] = {}
        self.current_well_index = 0
        self.current_tip_index = 0

    def allocate_well(self, var_name: str, bio_type: str = "sequence", sequence: Optional[str] = None) -> str:
        """Assigns a physical well coordinate on the reaction plate for a biological variable."""
        if var_name in self.allocated_wells:
            return self.allocated_wells[var_name]

        if self.current_well_index >= len(self.all_wells):
            raise RuntimeError("Reaction plate capacity exceeded (maximum 96 wells).")

        well = self.all_wells[self.current_well_index]
        self.current_well_index += 1

        self.allocated_wells[var_name] = well
        self.well_metadata[well] = {
            "variable": var_name,
            "bio_type": bio_type,
            "sequence": sequence,
            "current_volume_ul": 0.0,
            "max_volume_ul": 200.0
        }
        return well

    def get_well(self, var_name: str) -> str:
        if var_name not in self.allocated_wells:
            raise KeyError(f"Variable '{var_name}' has not been allocated to a physical well.")
        return self.allocated_wells[var_name]

    def next_tip(self) -> str:
        tip = self.all_wells[self.current_tip_index % len(self.all_wells)]
        self.current_tip_index += 1
        return tip


class LabCodeGenerator:
    """
    Physical Machine-Facing Backend:
    Translates BioScript AST or Intermediate Representation (IR) into
    concrete liquid-handling robot instructions (JSON protocol schema + Opentrons OT-2 script).
    """

    def __init__(self):
        self.deck = DeckManager()
        self.steps: List[Dict[str, Any]] = []
        self.step_counter = 1

    def generate(self, ast) -> Dict[str, Any]:
        """Walks the AST and generates physical laboratory protocol steps."""
        self.deck = DeckManager()
        self.steps = []
        self.step_counter = 1

        for node in ast:
            method_name = f"visit_{node.type}"
            if hasattr(self, method_name):
                getattr(self, method_name)(node)
            else:
                raise Exception(f"No lab-automation rule for node '{node.type}'")

        return self.get_protocol()

    def add_step(self, op: str, **kwargs):
        step_dict = {
            "step": self.step_counter,
            "operation": op,
            **kwargs
        }
        self.steps.append(step_dict)
        self.step_counter += 1

    def visit_sequence(self, node):
        """Physical step: Synthesize/allocate oligonucleotide into reaction well."""
        well = self.deck.allocate_well(node.name, bio_type="DNA", sequence=node.value)
        self.deck.well_metadata[well]["current_volume_ul"] = 20.0

        self.add_step(
            op="ALIQUOT_STOCK",
            target_slot=1,
            target_well=well,
            variable=node.name,
            volume_ul=20.0,
            description=f"Aliquot 20 uL of synthesized template '{node.name}' ({len(node.value)} bp) into Well {well}"
        )

    def visit_load(self, node):
        """Physical step: Transfer stock template from storage tube rack to reaction well."""
        well = self.deck.allocate_well(node.target, bio_type="DNA")
        self.deck.well_metadata[well]["current_volume_ul"] = 25.0

        tip = self.deck.next_tip()
        self.add_step(op="PICK_UP_TIP", tip_slot=3, tip_well=tip)
        self.add_step(
            op="TRANSFER",
            source_slot=2,
            source_well=self.deck.reagents["storage_fasta_rack"]["well"],
            target_slot=1,
            target_well=well,
            volume_ul=25.0,
            description=f"Transfer 25 uL stock template '{node.filename}' to Well {well} ('{node.target}')"
        )
        self.add_step(op="DROP_TIP", waste_slot=12)

    def visit_transcribe(self, node):
        """
        Physical step: In-vitro transcription protocol:
        1. Transfer template DNA to new reaction well.
        2. Pipette T7 RNA polymerase & rNTP master mix.
        3. Mix 3x.
        4. Incubate at 37°C for 2 hours (7200s).
        """
        src_well = self.deck.get_well(node.source)
        dest_well = self.deck.allocate_well(node.target, bio_type="RNA")

        # Transfer template
        tip1 = self.deck.next_tip()
        self.add_step(op="PICK_UP_TIP", tip_slot=3, tip_well=tip1)
        self.add_step(
            op="TRANSFER",
            source_slot=1,
            source_well=src_well,
            target_slot=1,
            target_well=dest_well,
            volume_ul=10.0,
            description=f"Transfer 10 uL DNA template '{node.source}' (Well {src_well}) to transcription Well {dest_well}"
        )
        self.add_step(op="DROP_TIP", waste_slot=12)

        # Add transcription master mix
        tip2 = self.deck.next_tip()
        mm_info = self.deck.reagents["transcription_master_mix"]
        self.add_step(op="PICK_UP_TIP", tip_slot=3, tip_well=tip2)
        self.add_step(
            op="TRANSFER",
            source_slot=mm_info["slot"],
            source_well=mm_info["well"],
            target_slot=1,
            target_well=dest_well,
            volume_ul=15.0,
            description=f"Add 15 uL Transcription Master Mix (T7 pol, rNTPs) from Tube {mm_info['well']} to Well {dest_well}"
        )
        self.add_step(
            op="MIX",
            target_slot=1,
            target_well=dest_well,
            volume_ul=20.0,
            repetitions=3,
            description=f"Mix transcription reaction in Well {dest_well} (3 cycles x 20 uL)"
        )
        self.add_step(op="DROP_TIP", waste_slot=12)

        # Incubate in thermocycler/incubator module
        self.add_step(
            op="INCUBATE",
            module_slot=7,
            temperature_c=37.0,
            duration_seconds=7200,
            description=f"Incubate reaction plate at 37°C for 2 hours for in-vitro transcription of '{node.target}'"
        )
        self.deck.well_metadata[dest_well]["current_volume_ul"] = 25.0

    def visit_translate(self, node):
        """
        Physical step: Cell-free protein synthesis (CFPS):
        1. Transfer RNA/nucleic acid transcript to synthesis well.
        2. Pipette cell-free ribosome translation extract & amino acids.
        3. Mix 5x.
        4. Incubate at 30°C for 4 hours (14400s).
        """
        src_well = self.deck.get_well(node.source)
        dest_well = self.deck.allocate_well(node.target, bio_type="PROTEIN")

        # Transfer transcript
        tip1 = self.deck.next_tip()
        self.add_step(op="PICK_UP_TIP", tip_slot=3, tip_well=tip1)
        self.add_step(
            op="TRANSFER",
            source_slot=1,
            source_well=src_well,
            target_slot=1,
            target_well=dest_well,
            volume_ul=10.0,
            description=f"Transfer 10 uL transcript '{node.source}' (Well {src_well}) to protein synthesis Well {dest_well}"
        )
        self.add_step(op="DROP_TIP", waste_slot=12)

        # Add cell-free translation extract
        tip2 = self.deck.next_tip()
        extract_info = self.deck.reagents["translation_extract_mix"]
        self.add_step(op="PICK_UP_TIP", tip_slot=3, tip_well=tip2)
        self.add_step(
            op="TRANSFER",
            source_slot=extract_info["slot"],
            source_well=extract_info["well"],
            target_slot=1,
            target_well=dest_well,
            volume_ul=20.0,
            description=f"Add 20 uL Cell-Free Protein Translation Extract from Tube {extract_info['well']} to Well {dest_well}"
        )
        self.add_step(
            op="MIX",
            target_slot=1,
            target_well=dest_well,
            volume_ul=22.0,
            repetitions=5,
            description=f"Mix cell-free translation reaction in Well {dest_well} (5 cycles x 22 uL)"
        )
        self.add_step(op="DROP_TIP", waste_slot=12)

        # Incubate for protein folding and translation
        self.add_step(
            op="INCUBATE",
            module_slot=7,
            temperature_c=30.0,
            duration_seconds=14400,
            description=f"Incubate reaction plate at 30°C for 4 hours for polypeptide synthesis of '{node.target}'"
        )
        self.deck.well_metadata[dest_well]["current_volume_ul"] = 30.0

    def visit_reverse(self, node):
        """Physical step: Invert sequence strand via reverse-primer extension or column inversion."""
        src_well = self.deck.get_well(node.source)
        dest_well = self.deck.allocate_well(node.target, bio_type="DNA")

        tip = self.deck.next_tip()
        self.add_step(op="PICK_UP_TIP", tip_slot=3, tip_well=tip)
        self.add_step(
            op="TRANSFER",
            source_slot=1,
            source_well=src_well,
            target_slot=1,
            target_well=dest_well,
            volume_ul=10.0,
            description=f"Transfer 10 uL sample '{node.source}' (Well {src_well}) for reverse strand generation into Well {dest_well}"
        )
        self.add_step(op="DROP_TIP", waste_slot=12)

    def visit_complement(self, node):
        """Physical step: Antiparallel Watson-Crick strand synthesis via polymerase extension."""
        src_well = self.deck.get_well(node.source)
        dest_well = self.deck.allocate_well(node.target, bio_type="DNA")

        tip1 = self.deck.next_tip()
        self.add_step(op="PICK_UP_TIP", tip_slot=3, tip_well=tip1)
        self.add_step(
            op="TRANSFER",
            source_slot=1,
            source_well=src_well,
            target_slot=1,
            target_well=dest_well,
            volume_ul=10.0,
            description=f"Aliquot 10 uL template '{node.source}' to Well {dest_well} for complement synthesis"
        )
        self.add_step(op="DROP_TIP", waste_slot=12)

        # Add extension master mix
        tip2 = self.deck.next_tip()
        pcr_info = self.deck.reagents["pcr_extension_mix"]
        self.add_step(op="PICK_UP_TIP", tip_slot=3, tip_well=tip2)
        self.add_step(
            op="TRANSFER",
            source_slot=pcr_info["slot"],
            source_well=pcr_info["well"],
            target_slot=1,
            target_well=dest_well,
            volume_ul=15.0,
            description=f"Add 15 uL PCR Extension Mix from Tube {pcr_info['well']} to Well {dest_well}"
        )
        self.add_step(
            op="MIX",
            target_slot=1,
            target_well=dest_well,
            volume_ul=18.0,
            repetitions=3,
            description=f"Mix extension reaction in Well {dest_well}"
        )
        self.add_step(op="DROP_TIP", waste_slot=12)

        # Thermocycle extension
        self.add_step(
            op="THERMOCYCLE",
            module_slot=7,
            cycles=[
                {"temperature_c": 95.0, "duration_s": 30, "step": "denature"},
                {"temperature_c": 55.0, "duration_s": 30, "step": "anneal"},
                {"temperature_c": 72.0, "duration_s": 60, "step": "extend"}
            ],
            total_cycles=30,
            description=f"Run 30-cycle PCR extension protocol to synthesize antiparallel complement '{node.target}'"
        )
        self.deck.well_metadata[dest_well]["current_volume_ul"] = 25.0

    def visit_gc(self, node):
        """Physical step: Spectrophotometric absorbance assay / thermal denaturation curve."""
        src_well = self.deck.get_well(node.source)
        dest_well = self.deck.allocate_well(node.target, bio_type="FLOAT")

        # Aliquot to optical plate
        tip = self.deck.next_tip()
        self.add_step(op="PICK_UP_TIP", tip_slot=3, tip_well=tip)
        self.add_step(
            op="TRANSFER",
            source_slot=1,
            source_well=src_well,
            target_slot=4,
            target_well=src_well,
            volume_ul=5.0,
            description=f"Transfer 5 uL aliquot of '{node.source}' to Optical Plate (Slot 4: Well {src_well})"
        )
        # Dilute with optical buffer
        water_info = self.deck.reagents["nuclease_free_water"]
        self.add_step(
            op="TRANSFER",
            source_slot=water_info["slot"],
            source_well=water_info["well"],
            target_slot=4,
            target_well=src_well,
            volume_ul=45.0,
            description="Add 45 uL nuclease-free diluent to optical measurement well"
        )
        self.add_step(
            op="MIX",
            target_slot=4,
            target_well=src_well,
            volume_ul=30.0,
            repetitions=3,
            description="Mix sample and diluent for optical measurement"
        )
        self.add_step(op="DROP_TIP", waste_slot=12)

        # Optical plate reader read
        self.add_step(
            op="OPTICAL_READ",
            plate_slot=4,
            well=src_well,
            measurement="absorbance_260nm_and_thermal_melt",
            result_variable=node.target,
            description=f"Perform UV absorbance (A260) and thermal melting assay to measure GC content for '{node.target}'"
        )

    def visit_print(self, node):
        """Physical step: Read measurement / record barcode and log to LIMS."""
        well = self.deck.get_well(node.value)
        meta = self.deck.well_metadata.get(well, {})
        bio_type = meta.get("bio_type", "UNKNOWN")

        self.add_step(
            op="MEASURE_AND_LOG",
            plate_slot=1,
            well=well,
            variable=node.value,
            bio_type=bio_type,
            description=f"Measure and archive sample '{node.value}' ({bio_type}) in Well {well} to LIMS"
        )

    def get_protocol(self) -> Dict[str, Any]:
        """Returns the full structured protocol dictionary."""
        return {
            "schema_version": "1.0-bioscript-physical",
            "protocol_name": "BioScript Automated Lab Protocol",
            "description": "Physical robotic liquid-handling protocol generated by BioScript Physical Backend",
            "deck_layout": self.deck.deck_slots,
            "reagents_reservoir": self.deck.reagents,
            "reaction_plate_map": self.deck.well_metadata,
            "total_physical_steps": len(self.steps),
            "steps": self.steps
        }

    def generate_opentrons_script(self) -> str:
        """Generates an executable Opentrons OT-2 Python protocol script."""
        script_lines = [
            "# =====================================================================",
            "# Opentrons OT-2 Protocol Script",
            "# Automatically compiled by BioScript Physical Backend",
            "# =====================================================================",
            "from opentrons import protocol_api",
            "",
            "metadata = {",
            "    'protocolName': 'BioScript Automated Genomic Protocol',",
            "    'author': 'BioScript Compiler (Physical Backend)',",
            "    'description': 'Executes BioScript liquid handling, transcription, and translation reactions',",
            "    'apiLevel': '2.14'",
            "}",
            "",
            "def run(protocol: protocol_api.ProtocolContext):",
            "    # Labware setup",
            "    reaction_plate = protocol.load_labware('corning_96_wellplate_360ul_flat', 1)",
            "    reagent_rack   = protocol.load_labware('opentrons_24_tuberack_generic_2ml_screwcap', 2)",
            "    tip_rack       = protocol.load_labware('opentrons_96_tiprack_300ul', 3)",
            "    optical_plate  = protocol.load_labware('corning_96_wellplate_360ul_flat', 4)",
            "    thermocycler   = protocol.load_module('thermocyclerModuleV1')",
            "    p300           = protocol.load_instrument('p300_single_gen2', 'left', tip_racks=[tip_rack])",
            "",
            "    protocol.comment('--- Starting BioScript Automated Protocol ---')",
            ""
        ]

        for step in self.steps:
            op = step["operation"]
            desc = step.get("description", "")
            script_lines.append(f"    # Step {step['step']}: {op} - {desc}")

            if op == "PICK_UP_TIP":
                script_lines.append("    p300.pick_up_tip()")
            elif op == "DROP_TIP":
                script_lines.append("    p300.drop_tip()")
            elif op == "TRANSFER":
                src_slot = step["source_slot"]
                src_well = step["source_well"]
                tgt_slot = step["target_slot"]
                tgt_well = step["target_well"]
                vol = step["volume_ul"]

                src_ref = f"reaction_plate['{src_well}']" if src_slot == 1 else (f"reagent_rack['{src_well}']" if src_slot == 2 else f"optical_plate['{src_well}']")
                tgt_ref = f"reaction_plate['{tgt_well}']" if tgt_slot == 1 else (f"reagent_rack['{tgt_well}']" if tgt_slot == 2 else f"optical_plate['{tgt_well}']")

                script_lines.append(f"    p300.aspirate({vol}, {src_ref})")
                script_lines.append(f"    p300.dispense({vol}, {tgt_ref})")
            elif op == "MIX":
                tgt_well = step["target_well"]
                vol = step["volume_ul"]
                reps = step["repetitions"]
                plate_ref = "reaction_plate" if step.get("target_slot", 1) == 1 else "optical_plate"
                script_lines.append(f"    p300.mix({reps}, {vol}, {plate_ref}['{tgt_well}'])")
            elif op == "INCUBATE":
                temp = step["temperature_c"]
                dur = step["duration_seconds"]
                script_lines.append(f"    thermocycler.set_block_temperature({temp})")
                script_lines.append(f"    protocol.delay(seconds={dur})")
            elif op == "THERMOCYCLE":
                cycles = step["total_cycles"]
                script_lines.append(f"    # Thermocycle profile: {cycles} cycles")
                script_lines.append("    thermocycler.execute_profile(")
                script_lines.append("        steps=[")
                for c in step["cycles"]:
                    script_lines.append(f"            {{'temperature': {c['temperature_c']}, 'hold_time_seconds': {c['duration_s']}}},")
                script_lines.append("        ],")
                script_lines.append(f"        repetitions={cycles}")
                script_lines.append("    )")
            elif op in ("OPTICAL_READ", "MEASURE_AND_LOG"):
                script_lines.append(f"    protocol.comment({json.dumps(f'READOUT: {desc}')})")

            script_lines.append("")

        script_lines.append("    protocol.comment('--- BioScript Lab Protocol Execution Completed ---')")
        return "\n".join(script_lines)

    def display(self):
        """Displays formatted physical lab protocol to console."""
        print("\n=======================================================")
        print("  BIOSCRIPT PHYSICAL LAB-AUTOMATION BACKEND")
        print("=======================================================")
        print("Target: Robotic Liquid Handler (Opentrons OT-2 / Autoprotocol)")
        print("\n--- REACTION PLATE WELL ALLOCATION ---")
        print(f"{'Variable':15}{'Well':10}{'BioType':12}{'Volume (uL)':15}{'Sequence/Detail'}")
        print("-" * 65)
        for well, meta in self.deck.well_metadata.items():
            seq = meta.get("sequence") or ""
            seq_snippet = (seq[:15] + "...") if len(seq) > 15 else seq
            print(f"{meta['variable']:15}{well:10}{meta['bio_type']:12}{meta['current_volume_ul']:<15.1f}{seq_snippet}")

        print("\n--- PHYSICAL ROBOTIC EXECUTION STEPS ---")
        for step in self.steps:
            print(f"Step {step['step']:2d} | {step['operation']:16} | {step.get('description', '')}")
        print("=======================================================\n")

    def save(self, json_filename="lab_protocol.json", opentrons_filename="opentrons_protocol.py"):
        """Saves generated protocol JSON and Opentrons robot script to the generated/ directory."""
        generated_folder = os.path.join(CURRENT_DIR, "generated")
        os.makedirs(generated_folder, exist_ok=True)

        json_path = os.path.join(generated_folder, json_filename)
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(self.get_protocol(), f, indent=2)
        print(f"Physical lab-automation protocol saved to:\n  {json_path}")

        opentrons_path = os.path.join(generated_folder, opentrons_filename)
        with open(opentrons_path, "w", encoding="utf-8") as f:
            f.write(self.generate_opentrons_script())
        print(f"Opentrons OT-2 executable robot script saved to:\n  {opentrons_path}")


if __name__ == "__main__":
    from parser import parser

    test_code = """
    sequence dna = "ATGCGTACC"
    transcribe dna -> rna
    translate rna -> protein
    reverse dna -> rev
    complement dna -> comp
    gc dna -> gcval
    print protein
    print gcval
    """

    ast = parser.parse(test_code)
    lab_gen = LabCodeGenerator()
    lab_gen.generate(ast)
    lab_gen.display()
    lab_gen.save()
