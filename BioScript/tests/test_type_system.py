import os
import sys
import unittest

# Ensure compiler root is in path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from parser import parser
from semantic import SemanticAnalyzer, BiologicalTypeError
from symbol_table import BioType, Strand


class TestBiologicalTypeSystem(unittest.TestCase):

    def setUp(self):
        self.analyzer = SemanticAnalyzer()

    def test_valid_translation_in_frame(self):
        code = '''
        sequence dna = "ATGCGTACC"
        translate dna -> protein
        '''
        ast = parser.parse(code)
        st = self.analyzer.analyze(ast)
        self.assertTrue(st.exists("protein"))
        self.assertEqual(st.get_bio_type("protein"), BioType.PROTEIN)
        self.assertEqual(st.get_length("protein"), 3)

    def test_out_of_frame_length_rejected(self):
        # 7 bp: 2 full codons + 1 leftover nucleotide (frameshift / incomplete codon)
        code = '''
        sequence dna = "ATGCGTA"
        translate dna -> protein
        '''
        ast = parser.parse(code)
        with self.assertRaises(BiologicalTypeError) as ctx:
            self.analyzer.analyze(ast)
        self.assertIn("Reading frame / length error", str(ctx.exception))
        self.assertIn("trailing 1 nucleotide", str(ctx.exception))

    def test_out_of_frame_length_8_rejected(self):
        # 8 bp: 2 full codons + 2 leftover nucleotides
        code = '''
        sequence dna = "ATGCGTAC"
        translate dna -> protein
        '''
        ast = parser.parse(code)
        with self.assertRaises(BiologicalTypeError) as ctx:
            self.analyzer.analyze(ast)
        self.assertIn("Reading frame / length error", str(ctx.exception))
        self.assertIn("trailing 2 nucleotide", str(ctx.exception))

    def test_reverse_strand_translation_rejected(self):
        # Reversing a 5'->3' sequence yields a 3'->5' sequence; translation requires 5'->3'
        code = '''
        sequence dna = "ATGCGTACC"
        reverse dna -> rev
        translate rev -> protein
        '''
        ast = parser.parse(code)
        with self.assertRaises(BiologicalTypeError) as ctx:
            self.analyzer.analyze(ast)
        self.assertIn("3'->5'", str(ctx.exception))
        self.assertIn("Ribosomal translation", str(ctx.exception))

    def test_complement_strand_translation_rejected(self):
        # Antiparallel complement yields a 3'->5' strand; direct translation is invalid
        code = '''
        sequence dna = "ATGCGTACC"
        complement dna -> comp
        translate comp -> protein
        '''
        ast = parser.parse(code)
        with self.assertRaises(BiologicalTypeError) as ctx:
            self.analyzer.analyze(ast)
        self.assertIn("3'->5'", str(ctx.exception))

    def test_reverse_complement_restores_5to3_sense_strand(self):
        # Complement (3'->5') followed by Reverse (5'->3') restores sense strand
        code = '''
        sequence dna = "ATGCGTACC"
        complement dna -> comp
        reverse comp -> revcomp
        translate revcomp -> protein
        '''
        ast = parser.parse(code)
        st = self.analyzer.analyze(ast)
        self.assertTrue(st.exists("protein"))
        self.assertEqual(st.get_strand("comp"), Strand.THREE_TO_FIVE)
        self.assertEqual(st.get_strand("revcomp"), Strand.FIVE_TO_THREE)
        self.assertEqual(st.get_bio_type("protein"), BioType.PROTEIN)

    def test_complement_protein_rejected(self):
        code = '''
        sequence dna = "ATGCGTACC"
        translate dna -> protein
        complement protein -> bad
        '''
        ast = parser.parse(code)
        with self.assertRaises(BiologicalTypeError) as ctx:
            self.analyzer.analyze(ast)
        self.assertIn("Cannot complement", str(ctx.exception))
        self.assertIn("PROTEIN", str(ctx.exception))

    def tesr_transcribe_protein_rejected(self):
        code = '''
        sequence dna = "ATGCGTACC"
        translate dna -> protein
        transcribe protein -> bad
        '''
        ast = parser.parse(code)
        with self.assertRaises(BiologicalTypeError) as ctx:
            self.analyzer.analyze(ast)
        self.assertIn("Cannot transcribe", str(ctx.exception))
        self.assertIn("PROTEIN", str(ctx.exception))

    def test_transcribe_rna_rejected(self):
        code = '''
        sequence dna = "ATGCGTACC"
        transcribe dna -> rna
        transcribe rna -> bad
        '''
        ast = parser.parse(code)
        with self.assertRaises(BiologicalTypeError) as ctx:
            self.analyzer.analyze(ast)
        self.assertIn("already of type RNA", str(ctx.exception))

    def test_translate_protein_rejected(self):
        code = '''
        sequence dna = "ATGCGTACC"
        translate dna -> protein
        translate protein -> bad
        '''
        ast = parser.parse(code)
        with self.assertRaises(BiologicalTypeError) as ctx:
            self.analyzer.analyze(ast)
        self.assertIn("already of type PROTEIN", str(ctx.exception))

    def test_gc_content_protein_rejected(self):
        code = '''
        sequence dna = "ATGCGTACC"
        translate dna -> protein
        gc protein -> val
        '''
        ast = parser.parse(code)
        with self.assertRaises(BiologicalTypeError) as ctx:
            self.analyzer.analyze(ast)
        self.assertIn("Cannot calculate GC content", str(ctx.exception))
        self.assertIn("PROTEIN", str(ctx.exception))

    def test_mixed_dna_rna_alphabet_rejected(self):
        # Sequence with both T (DNA) and U (RNA)
        code = '''
        sequence bad = "ATGCU"
        '''
        ast = parser.parse(code)
        with self.assertRaises(BiologicalTypeError) as ctx:
            self.analyzer.analyze(ast)
        self.assertIn("both Thymine (T) and Uracil (U)", str(ctx.exception))

    def test_invalid_nucleotide_alphabet_rejected(self):
        # Invalid bases Z, X
        code = '''
        sequence bad = "ATGCXZ"
        '''
        ast = parser.parse(code)
        with self.assertRaises(BiologicalTypeError) as ctx:
            self.analyzer.analyze(ast)
        self.assertIn("Invalid nucleotide sequence", str(ctx.exception))

    def test_rna_translation_accepted(self):
        code = '''
        sequence mrna = "AUGCGUACC"
        translate mrna -> protein
        '''
        ast = parser.parse(code)
        st = self.analyzer.analyze(ast)
        self.assertEqual(st.get_bio_type("mrna"), BioType.RNA)
        self.assertEqual(st.get_bio_type("protein"), BioType.PROTEIN)
        self.assertEqual(st.get_length("protein"), 3)

    def test_full_valid_pipeline_symbol_table(self):
        code = '''
        sequence dna = "ATGCGTACC"
        transcribe dna -> rna
        translate dna -> protein
        reverse dna -> rev
        complement dna -> comp
        gc dna -> gcvalue
        print protein
        '''
        ast = parser.parse(code)
        st = self.analyzer.analyze(ast)
        
        # Verify symbol table entries and backwards-compatible keys
        self.assertEqual(st.lookup("dna")["bio_type"], BioType.DNA)
        self.assertEqual(st.lookup("dna")["strand"], Strand.FIVE_TO_THREE)
        self.assertEqual(st.lookup("dna")["frame"], 0)
        self.assertEqual(st.lookup("dna")["length"], 9)
        self.assertEqual(st.lookup("dna")["bytes"], 8)
        self.assertEqual(st.lookup("dna")["datatype"], "sequence")

        self.assertEqual(st.lookup("rna")["bio_type"], BioType.RNA)
        self.assertEqual(st.lookup("rna")["strand"], Strand.FIVE_TO_THREE)
        self.assertEqual(st.lookup("rna")["length"], 9)

        self.assertEqual(st.lookup("protein")["bio_type"], BioType.PROTEIN)
        self.assertEqual(st.lookup("protein")["length"], 3)
        self.assertEqual(st.lookup("protein")["strand"], Strand.NA)

        self.assertEqual(st.lookup("rev")["strand"], Strand.THREE_TO_FIVE)
        self.assertEqual(st.lookup("comp")["strand"], Strand.THREE_TO_FIVE)
        self.assertEqual(st.lookup("gcvalue")["bio_type"], BioType.FLOAT)


if __name__ == '__main__':
    unittest.main()
