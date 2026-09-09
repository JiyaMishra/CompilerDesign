import os
from symbol_table import SymbolTable, BioType, Strand


class BiologicalTypeError(Exception):
    """Raised when an operation violates compile-time biological domain invariants."""
    pass


class SemanticAnalyzer:

    def __init__(self):
        self.symbol_table = SymbolTable()

    def analyze(self, ast):
        for node in ast:
            method_name = f"visit_{node.type}"
            method = getattr(self, method_name, self.generic_visit)
            method(node)

        return self.symbol_table

    def generic_visit(self, node):
        raise Exception(f"No semantic rule for {node.type}")

    def visit_sequence(self, node):
        seq = node.value.upper()
        has_u = "U" in seq
        has_t = "T" in seq

        if has_u and has_t:
            raise BiologicalTypeError(
                f"Invalid sequence '{seq}' in declaration of '{node.name}': "
                "Sequence cannot contain both Thymine (T) and Uracil (U)."
            )

        valid_bases = "ACGU" if has_u else "ACGT"
        for base in seq:
            if base not in valid_bases:
                raise BiologicalTypeError(
                    f"Invalid nucleotide sequence '{seq}' in declaration of '{node.name}'. "
                    f"Only {', '.join(valid_bases)} are allowed for {'RNA' if has_u else 'DNA'}."
                )

        bio_type = BioType.RNA if has_u else BioType.DNA
        self.symbol_table.insert(
            node.name,
            "sequence",
            value=seq,
            bio_type=bio_type,
            strand=Strand.FIVE_TO_THREE,
            frame=0,
            length=len(seq)
        )

    def visit_load(self, node):
        if not os.path.exists(node.filename):
            raise Exception(f"FASTA file '{node.filename}' not found.")

        bio_type = BioType.DNA
        length = None
        try:
            from Bio import SeqIO
            record = SeqIO.read(node.filename, "fasta")
            seq_str = str(record.seq).upper()
            length = len(seq_str)
            if "U" in seq_str and "T" not in seq_str:
                bio_type = BioType.RNA
            else:
                bio_type = BioType.DNA
        except Exception:
            pass

        self.symbol_table.insert(
            node.target,
            "sequence",
            bio_type=bio_type,
            strand=Strand.FIVE_TO_THREE,
            frame=0,
            length=length
        )

    def visit_transcribe(self, node):
        if not self.symbol_table.exists(node.source):
            raise Exception(f"Variable '{node.source}' not declared.")

        src = self.symbol_table.lookup(node.source)
        src_bio_type = src.get("bio_type")
        src_strand = src.get("strand")

        if src_bio_type == BioType.PROTEIN:
            raise BiologicalTypeError(
                f"Cannot transcribe '{node.source}': Variable is of type PROTEIN. "
                "Under the Central Dogma of molecular biology, transcription only operates on DNA templates."
            )

        if src_bio_type == BioType.RNA:
            raise BiologicalTypeError(
                f"Cannot transcribe '{node.source}': Variable is already of type RNA. "
                "Transcription generates RNA from a DNA template."
            )

        if src_bio_type not in (BioType.DNA, BioType.UNKNOWN):
            raise BiologicalTypeError(
                f"Cannot transcribe '{node.source}': Source must be a DNA sequence, got '{src_bio_type}'."
            )

        if src_strand == Strand.THREE_TO_FIVE:
            raise BiologicalTypeError(
                f"Cannot transcribe '{node.source}': Sequence is oriented 3'->5'. "
                "Transcription requires a 5'->3' sense strand."
            )

        self.symbol_table.insert(
            node.target,
            "sequence",
            bio_type=BioType.RNA,
            strand=Strand.FIVE_TO_THREE,
            frame=src.get("frame", 0),
            length=src.get("length")
        )

    def visit_translate(self, node):
        if not self.symbol_table.exists(node.source):
            raise Exception(f"Variable '{node.source}' not declared.")

        src = self.symbol_table.lookup(node.source)
        src_bio_type = src.get("bio_type")
        src_strand = src.get("strand")
        src_frame = src.get("frame", 0)
        src_len = src.get("length")

        if src_bio_type == BioType.PROTEIN:
            raise BiologicalTypeError(
                f"Cannot translate '{node.source}': Variable is already of type PROTEIN. "
                "Translation synthesizes proteins from nucleic acid transcripts (DNA/mRNA)."
            )

        if src_bio_type not in (BioType.DNA, BioType.RNA, BioType.UNKNOWN):
            raise BiologicalTypeError(
                f"Cannot translate '{node.source}': Source must be DNA or RNA, got '{src_bio_type}'."
            )

        if src_strand == Strand.THREE_TO_FIVE:
            raise BiologicalTypeError(
                f"Cannot translate '{node.source}': Sequence is oriented 3'->5'. "
                "Ribosomal translation strictly occurs along the 5'->3' direction of the transcript. "
                "(To translate the antisense strand, reverse complement it to 5'->3' orientation first)."
            )

        if src_frame != 0:
            raise BiologicalTypeError(
                f"Reading frame error in '{node.source}': Sequence is in reading frame {src_frame}. "
                "Ribosomal translation requires an in-frame (frame 0) alignment."
            )

        if src_len is not None and src_len % 3 != 0:
            remainder = src_len % 3
            raise BiologicalTypeError(
                f"Reading frame / length error in '{node.source}': Sequence length is {src_len} bp, "
                f"which is not a multiple of 3 (trailing {remainder} nucleotide(s)). "
                "Translating an incomplete codon garbles the polypeptide reading frame."
            )

        prot_len = src_len // 3 if src_len is not None else None
        self.symbol_table.insert(
            node.target,
            "protein",
            bio_type=BioType.PROTEIN,
            strand=Strand.NA,
            frame="N/A",
            length=prot_len
        )

    def visit_reverse(self, node):
        if not self.symbol_table.exists(node.source):
            raise Exception(f"Variable '{node.source}' not declared.")

        src = self.symbol_table.lookup(node.source)
        src_bio_type = src.get("bio_type")
        src_strand = src.get("strand")
        src_frame = src.get("frame", 0)
        src_len = src.get("length")

        if src_bio_type in (BioType.DNA, BioType.RNA):
            new_strand = Strand.THREE_TO_FIVE if src_strand == Strand.FIVE_TO_THREE else Strand.FIVE_TO_THREE
            data_type = "sequence"
        elif src_bio_type == BioType.PROTEIN:
            new_strand = Strand.NA
            data_type = "protein"
        else:
            new_strand = Strand.NA
            data_type = src.get("datatype", "sequence")

        self.symbol_table.insert(
            node.target,
            data_type,
            bio_type=src_bio_type,
            strand=new_strand,
            frame=src_frame,
            length=src_len
        )

    def visit_complement(self, node):
        if not self.symbol_table.exists(node.source):
            raise Exception(f"Variable '{node.source}' not declared.")

        src = self.symbol_table.lookup(node.source)
        src_bio_type = src.get("bio_type")
        src_strand = src.get("strand")
        src_frame = src.get("frame", 0)
        src_len = src.get("length")

        if src_bio_type == BioType.PROTEIN:
            raise BiologicalTypeError(
                f"Cannot complement '{node.source}': Variable is of type PROTEIN. "
                "Complementarity (Watson-Crick base pairing) is only defined for nucleic acids (DNA/RNA), "
                "not amino acid polypeptides."
            )

        if src_bio_type not in (BioType.DNA, BioType.RNA, BioType.UNKNOWN):
            raise BiologicalTypeError(
                f"Cannot complement '{node.source}': Source must be nucleic acid (DNA/RNA), got '{src_bio_type}'."
            )

        # In molecular biology, Watson-Crick base pairing is antiparallel.
        # Base complementing a 5'->3' sequence yields the antiparallel 3'->5' strand.
        new_strand = Strand.THREE_TO_FIVE if src_strand == Strand.FIVE_TO_THREE else Strand.FIVE_TO_THREE

        self.symbol_table.insert(
            node.target,
            "sequence",
            bio_type=src_bio_type,
            strand=new_strand,
            frame=src_frame,
            length=src_len
        )

    def visit_gc(self, node):
        if not self.symbol_table.exists(node.source):
            raise Exception(f"Variable '{node.source}' not declared.")

        src = self.symbol_table.lookup(node.source)
        src_bio_type = src.get("bio_type")

        if src_bio_type == BioType.PROTEIN:
            raise BiologicalTypeError(
                f"Cannot calculate GC content of '{node.source}': Variable is of type PROTEIN. "
                "GC content is only defined for nucleotide sequences (DNA/RNA)."
            )

        if src_bio_type not in (BioType.DNA, BioType.RNA, BioType.UNKNOWN):
            raise BiologicalTypeError(
                f"Cannot calculate GC content of '{node.source}': Source must be nucleic acid, got '{src_bio_type}'."
            )

        self.symbol_table.insert(
            node.target,
            "float",
            bio_type=BioType.FLOAT,
            strand=Strand.NA,
            frame="N/A",
            length=None
        )

    def visit_print(self, node):
        if not self.symbol_table.exists(node.value):
            raise Exception(f"Variable '{node.value}' not declared.")


if __name__ == "__main__":
    from parser import parser

    valid_code = """
    sequence dna = "ATGCGTACC"
    transcribe dna -> rna
    translate dna -> protein
    reverse dna -> rev
    complement dna -> comp
    gc dna -> gcvalue
    print protein
    """

    ast = parser.parse(valid_code)
    analyzer = SemanticAnalyzer()
    symbol_table = analyzer.analyze(ast)
    symbol_table.display()

    # Demonstrate compile-time biological type safety check
    print("\nDemonstrating Biological Safety Checking:")

    bad_complement = """
    sequence dna = "ATGCGTACC"
    translate dna -> protein
    complement protein -> bad
    """
    try:
        SemanticAnalyzer().analyze(parser.parse(bad_complement))
    except BiologicalTypeError as e:
        print(f"Caught illegal complement: {e}")

    bad_frame = """
    sequence dna = "ATGCGTA"
    translate dna -> bad_protein
    """
    try:
        SemanticAnalyzer().analyze(parser.parse(bad_frame))
    except BiologicalTypeError as e:
        print(f"Caught illegal frameshift translation: {e}")

    bad_strand = """
    sequence dna = "ATGCGTACC"
    reverse dna -> rev
    translate rev -> bad_strand_protein
    """
    try:
        SemanticAnalyzer().analyze(parser.parse(bad_strand))
    except BiologicalTypeError as e:
        print(f"Caught illegal 3'->5' strand translation: {e}")