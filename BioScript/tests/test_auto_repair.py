import os
import sys
import unittest

# Ensure BioScript directory is in path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from auto_repair import (
    CompilerValidator,
    AutoRepairEngine,
    MockLLMClient,
    ValidationResult
)
from symbol_table import BioType, Strand


class TestCompilerValidator(unittest.TestCase):
    """Tests the compiler frontend validator (syntax + semantic + biological invariants)."""

    def setUp(self):
        self.validator = CompilerValidator()

    def test_valid_code_passes(self):
        code = '''
        sequence dna = "ATGCGTACC"
        transcribe dna -> rna
        translate dna -> protein
        print protein
        '''
        res = self.validator.validate(code)
        self.assertTrue(res.is_valid)
        self.assertIsNone(res.error_message)
        self.assertIsNotNone(res.ast)
        self.assertIsNotNone(res.symbol_table)

    def test_syntax_error_caught(self):
        # Python-style assignment not valid BioScript grammar
        code = 'dna = "ATGCGTACC"'
        res = self.validator.validate(code)
        self.assertFalse(res.is_valid)
        self.assertEqual(res.stage, "syntax")
        self.assertEqual(res.error_type, "SyntaxError")
        self.assertIn("Syntax error", res.error_message)

    def test_undefined_variable_caught(self):
        code = '''
        transcribe unknown_gene -> rna
        '''
        res = self.validator.validate(code)
        self.assertFalse(res.is_valid)
        self.assertEqual(res.stage, "semantic")
        self.assertIn("Variable 'unknown_gene' not declared", res.error_message)

    def test_biological_strand_error_caught(self):
        # 3'->5' strand direct translation violation
        code = '''
        sequence dna = "ATGCGTACC"
        reverse dna -> rev
        translate rev -> protein
        '''
        res = self.validator.validate(code)
        self.assertFalse(res.is_valid)
        self.assertEqual(res.stage, "biological")
        self.assertEqual(res.error_type, "BiologicalTypeError")
        self.assertIn("3'->5'", res.error_message)

    def test_biological_codon_length_error_caught(self):
        # 7 bp not divisible by 3
        code = '''
        sequence dna = "ATGCGTA"
        translate dna -> protein
        '''
        res = self.validator.validate(code)
        self.assertFalse(res.is_valid)
        self.assertEqual(res.stage, "biological")
        self.assertEqual(res.error_type, "BiologicalTypeError")
        self.assertIn("Reading frame / length error", res.error_message)


class TestAutoRepairClosedLoop(unittest.TestCase):
    """Tests the multi-turn closed-loop compiler-in-the-loop auto-repair mechanism."""

    def test_first_pass_success(self):
        # Scenario: LLM generates valid BioScript on attempt 1
        mock = MockLLMClient(responses=[
            '''
            sequence dna = "ATGCGTACC"
            transcribe dna -> rna
            print rna
            '''
        ])
        engine = AutoRepairEngine(client=mock, max_retries=3, verbose=False)
        result = engine.generate_and_repair("transcribe my gene to rna and print it")

        self.assertTrue(result.success)
        self.assertEqual(result.total_attempts, 1)
        self.assertEqual(len(result.history), 1)
        self.assertTrue(result.history[0].is_valid)
        self.assertIn("transcribe", result.final_code)

    def test_syntax_error_auto_repair(self):
        # Scenario: LLM first generates invalid python syntax, compiler rejects, LLM repairs
        engine = AutoRepairEngine(
            client=MockLLMClient(scenario="syntax_repair"),
            max_retries=3,
            verbose=False
        )
        result = engine.generate_and_repair("create a dna sequence and print it")

        self.assertTrue(result.success)
        self.assertEqual(result.total_attempts, 2)
        self.assertEqual(len(result.history), 2)

        # Attempt 1 was rejected by parser
        self.assertFalse(result.history[0].is_valid)
        self.assertEqual(result.history[0].error_stage, "syntax")
        self.assertIn("Syntax error", result.history[0].error_message)
        self.assertIn("COMPILER VERIFICATION FAILURE", result.history[0].repair_prompt)

        # Attempt 2 was accepted
        self.assertTrue(result.history[1].is_valid)
        self.assertIn("sequence gene", result.final_code)

    def test_undefined_variable_auto_repair(self):
        # Scenario: LLM misses variable declaration, semantic analyzer catches it, LLM repairs
        engine = AutoRepairEngine(
            client=MockLLMClient(scenario="undefined_variable_repair"),
            max_retries=3,
            verbose=False
        )
        result = engine.generate_and_repair("transcribe dna to rna and print it")

        self.assertTrue(result.success)
        self.assertEqual(result.total_attempts, 2)
        self.assertFalse(result.history[0].is_valid)
        self.assertEqual(result.history[0].error_stage, "semantic")
        self.assertIn("Variable 'dna' not declared", result.history[0].error_message)

        self.assertTrue(result.history[1].is_valid)
        self.assertIn("sequence dna", result.final_code)

    def test_biological_strand_polarity_auto_repair(self):
        # Scenario: LLM tries translating 3'->5' reversed strand directly.
        # Compiler catches BiologicalTypeError (3'->5' strand polarity).
        # LLM receives error diagnostic and performs reverse complement before translating.
        engine = AutoRepairEngine(
            client=MockLLMClient(scenario="strand_polarity_repair"),
            max_retries=3,
            verbose=False
        )
        result = engine.generate_and_repair("reverse complement and translate gene")

        self.assertTrue(result.success)
        self.assertEqual(result.total_attempts, 2)
        self.assertFalse(result.history[0].is_valid)
        self.assertEqual(result.history[0].error_stage, "biological")
        self.assertIn("3'->5'", result.history[0].error_message)

        # Repaired output successfully restores 5'->3' sense strand
        self.assertTrue(result.history[1].is_valid)
        self.assertIn("complement gene -> comp", result.final_code)
        self.assertIn("reverse comp -> revcomp", result.final_code)
        self.assertIn("translate revcomp -> protein", result.final_code)

    def test_biological_reading_frame_auto_repair(self):
        # Scenario: LLM generates 7 bp sequence (not divisible by 3) for translation.
        # Compiler catches BiologicalTypeError (frameshift / incomplete codon).
        # LLM repairs by using in-frame 9 bp sequence.
        engine = AutoRepairEngine(
            client=MockLLMClient(scenario="reading_frame_repair"),
            max_retries=3,
            verbose=False
        )
        result = engine.generate_and_repair("translate dna to protein")

        self.assertTrue(result.success)
        self.assertEqual(result.total_attempts, 2)
        self.assertFalse(result.history[0].is_valid)
        self.assertEqual(result.history[0].error_stage, "biological")
        self.assertIn("Reading frame / length error", result.history[0].error_message)

        self.assertTrue(result.history[1].is_valid)
        self.assertIn("ATGCGTACC", result.final_code)

    def test_biological_central_dogma_auto_repair(self):
        # Scenario: LLM translates protein, violating Central Dogma.
        # Compiler catches BiologicalTypeError (variable already PROTEIN).
        # LLM fixes logic.
        engine = AutoRepairEngine(
            client=MockLLMClient(scenario="central_dogma_repair"),
            max_retries=3,
            verbose=False
        )
        result = engine.generate_and_repair("transcribe and translate gene")

        self.assertTrue(result.success)
        self.assertEqual(result.total_attempts, 2)
        self.assertFalse(result.history[0].is_valid)
        self.assertEqual(result.history[0].error_stage, "biological")
        self.assertIn("already of type PROTEIN", result.history[0].error_message)

        self.assertTrue(result.history[1].is_valid)

    def test_retries_exhausted_failure(self):
        # Scenario: LLM persistently produces invalid statements beyond max_retries
        bad_client = MockLLMClient(responses=[
            "invalid statement 1",
            "invalid statement 2",
            "invalid statement 3"
        ])
        engine = AutoRepairEngine(client=bad_client, max_retries=3, verbose=False)
        result = engine.generate_and_repair("perform impossible analysis")

        self.assertFalse(result.success)
        self.assertEqual(result.total_attempts, 3)
        self.assertEqual(len(result.history), 3)
        self.assertIsNotNone(result.error)

    def test_markdown_code_fence_stripping(self):
        # Scenario: LLM wraps output in ```bioscript ... ``` fences
        raw = """Here is your code:
```bioscript
sequence dna = "ATGCGTACC"
print dna
```
Hope that helps!"""
        extracted = AutoRepairEngine.extract_code(raw)
        self.assertEqual(extracted, 'sequence dna = "ATGCGTACC"\nprint dna')


if __name__ == '__main__':
    unittest.main()
