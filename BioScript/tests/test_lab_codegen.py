import os
import sys
import unittest
import json

# Ensure BioScript directory is in path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from parser import parser
from lab_codegen import DeckManager, LabCodeGenerator


class TestDeckManager(unittest.TestCase):
    """Tests the robotic deck layout, labware slots, and physical well allocation."""

    def setUp(self):
        self.deck = DeckManager()

    def test_well_allocation_sequential(self):
        w1 = self.deck.allocate_well("dna", bio_type="DNA")
        w2 = self.deck.allocate_well("rna", bio_type="RNA")
        self.assertEqual(w1, "A1")
        self.assertEqual(w2, "A2")

    def test_existing_variable_idempotence(self):
        w1 = self.deck.allocate_well("dna", bio_type="DNA")
        w2 = self.deck.allocate_well("dna", bio_type="DNA")
        self.assertEqual(w1, w2)

    def test_unallocated_lookup_raises(self):
        with self.assertRaises(KeyError):
            self.deck.get_well("nonexistent")

    def test_tip_cycling(self):
        t1 = self.deck.next_tip()
        t2 = self.deck.next_tip()
        self.assertEqual(t1, "A1")
        self.assertEqual(t2, "A2")


class TestLabCodeGenerator(unittest.TestCase):
    """Tests translation of BioScript AST into robotic liquid-handling protocol steps."""

    def setUp(self):
        self.lab_gen = LabCodeGenerator()

    def test_sequence_declaration(self):
        code = 'sequence dna = "ATGCGTACC"'
        ast = parser.parse(code)
        protocol = self.lab_gen.generate(ast)

        self.assertEqual(len(self.lab_gen.steps), 1)
        step = self.lab_gen.steps[0]
        self.assertEqual(step["operation"], "ALIQUOT_STOCK")
        self.assertEqual(step["target_well"], "A1")
        self.assertEqual(step["volume_ul"], 20.0)

    def test_transcription_protocol_steps(self):
        code = '''
        sequence dna = "ATGCGTACC"
        transcribe dna -> rna
        '''
        ast = parser.parse(code)
        protocol = self.lab_gen.generate(ast)

        ops = [s["operation"] for s in self.lab_gen.steps]
        self.assertIn("ALIQUOT_STOCK", ops)
        self.assertIn("TRANSFER", ops)
        self.assertIn("MIX", ops)
        self.assertIn("INCUBATE", ops)

        # Verify incubation temperature and time for enzymatic transcription
        incubate_step = next(s for s in self.lab_gen.steps if s["operation"] == "INCUBATE")
        self.assertEqual(incubate_step["temperature_c"], 37.0)
        self.assertEqual(incubate_step["duration_seconds"], 7200)

    def test_translation_protocol_steps(self):
        code = '''
        sequence dna = "ATGCGTACC"
        translate dna -> protein
        '''
        ast = parser.parse(code)
        protocol = self.lab_gen.generate(ast)

        incubate_step = next(s for s in self.lab_gen.steps if s["operation"] == "INCUBATE")
        # Cell-free protein synthesis: 30°C for 4 hours
        self.assertEqual(incubate_step["temperature_c"], 30.0)
        self.assertEqual(incubate_step["duration_seconds"], 14400)

    def test_complement_thermocycle_steps(self):
        code = '''
        sequence dna = "ATGCGTACC"
        complement dna -> comp
        '''
        ast = parser.parse(code)
        protocol = self.lab_gen.generate(ast)

        thermocycle_step = next(s for s in self.lab_gen.steps if s["operation"] == "THERMOCYCLE")
        self.assertEqual(thermocycle_step["total_cycles"], 30)
        self.assertEqual(len(thermocycle_step["cycles"]), 3)

    def test_gc_optical_spectrophotometry_steps(self):
        code = '''
        sequence dna = "ATGCGTACC"
        gc dna -> gcval
        '''
        ast = parser.parse(code)
        protocol = self.lab_gen.generate(ast)

        optical_step = next(s for s in self.lab_gen.steps if s["operation"] == "OPTICAL_READ")
        self.assertEqual(optical_step["plate_slot"], 4)
        self.assertIn("absorbance_260nm", optical_step["measurement"])

    def test_load_fasta_protocol_step(self):
        code = 'load "examples/gene.fasta" -> dna'
        ast = parser.parse(code)
        protocol = self.lab_gen.generate(ast)

        transfer_step = next(s for s in self.lab_gen.steps if s["operation"] == "TRANSFER")
        self.assertEqual(transfer_step["source_slot"], 2)
        self.assertEqual(transfer_step["target_slot"], 1)

    def test_protocol_json_schema(self):
        code = '''
        sequence dna = "ATGCGTACC"
        transcribe dna -> rna
        print rna
        '''
        ast = parser.parse(code)
        protocol = self.lab_gen.generate(ast)

        self.assertIn("schema_version", protocol)
        self.assertIn("deck_layout", protocol)
        self.assertIn("reagents_reservoir", protocol)
        self.assertIn("reaction_plate_map", protocol)
        self.assertIn("steps", protocol)
        self.assertGreater(len(protocol["steps"]), 0)

    def test_opentrons_script_generation(self):
        code = '''
        sequence dna = "ATGCGTACC"
        transcribe dna -> rna
        '''
        ast = parser.parse(code)
        self.lab_gen.generate(ast)
        ot_script = self.lab_gen.generate_opentrons_script()

        self.assertIn("from opentrons import protocol_api", ot_script)
        self.assertIn("protocol.load_labware('corning_96_wellplate_360ul_flat', 1)", ot_script)
        self.assertIn("p300.aspirate", ot_script)
        self.assertIn("p300.dispense", ot_script)
        self.assertIn("thermocycler.set_block_temperature", ot_script)


if __name__ == '__main__':
    unittest.main()
