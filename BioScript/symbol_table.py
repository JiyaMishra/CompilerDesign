class BioType:
    DNA = "DNA"
    RNA = "RNA"
    PROTEIN = "PROTEIN"
    FLOAT = "FLOAT"
    UNKNOWN = "UNKNOWN"


class Strand:
    FIVE_TO_THREE = "5'->3'"
    THREE_TO_FIVE = "3'->5'"
    NA = "N/A"


class SymbolTable:
    def __init__(self):
        self.table = {}
        self.next_address = 1000

    def insert(
        self,
        name,
        data_type,
        value=None,
        bio_type=None,
        strand=None,
        frame=None,
        length=None
    ):
        if name in self.table:
            raise Exception(f"Variable '{name}' already declared.")

        # Infer default biological metadata if not explicitly provided
        if bio_type is None:
            if data_type == "protein":
                bio_type = BioType.PROTEIN
                strand = Strand.NA
                frame = "N/A"
            elif data_type == "float":
                bio_type = BioType.FLOAT
                strand = Strand.NA
                frame = "N/A"
            elif data_type == "sequence":
                bio_type = BioType.DNA
                strand = Strand.FIVE_TO_THREE
                frame = 0
            else:
                bio_type = BioType.UNKNOWN
                strand = Strand.NA
                frame = "N/A"

        if strand is None:
            strand = Strand.FIVE_TO_THREE if bio_type in (BioType.DNA, BioType.RNA) else Strand.NA

        if frame is None:
            frame = 0 if bio_type in (BioType.DNA, BioType.RNA) else "N/A"

        if length is None and value is not None and isinstance(value, str):
            length = len(value)

        self.table[name] = {
            "datatype": data_type,
            "bio_type": bio_type,
            "strand": strand,
            "frame": frame,
            "length": length,
            "value": value,
            "address": self.next_address,
            "bytes": 8
        }

        self.next_address += 8

    def exists(self, name):
        return name in self.table

    def lookup(self, name):
        return self.table.get(name)

    def get_bio_type(self, name):
        info = self.lookup(name)
        return info.get("bio_type") if info else None

    def get_strand(self, name):
        info = self.lookup(name)
        return info.get("strand") if info else None

    def get_frame(self, name):
        info = self.lookup(name)
        return info.get("frame") if info else None

    def get_length(self, name):
        info = self.lookup(name)
        return info.get("length") if info else None

    def update(self, name, value):
        if name not in self.table:
            raise Exception(f"Variable '{name}' not declared.")

        self.table[name]["value"] = value

    def update_bio_metadata(self, name, bio_type=None, strand=None, frame=None, length=None):
        if name not in self.table:
            raise Exception(f"Variable '{name}' not declared.")

        if bio_type is not None:
            self.table[name]["bio_type"] = bio_type
        if strand is not None:
            self.table[name]["strand"] = strand
        if frame is not None:
            self.table[name]["frame"] = frame
        if length is not None:
            self.table[name]["length"] = length

    def display(self):
        print("\n========== SYMBOL TABLE (BIOLOGICAL TYPE SYSTEM) ==========\n")

        header = "{:<12} {:<10} {:<10} {:<10} {:<8} {:<10} {:<10} {}".format(
            "Variable",
            "Datatype",
            "BioType",
            "Strand",
            "Frame",
            "Length",
            "Address",
            "Value"
        )
        print(header)
        print("-" * len(header))

        for name, info in self.table.items():
            bio_type = info.get("bio_type", "N/A")
            raw_len = info.get("length")
            if raw_len is not None:
                if bio_type in (BioType.DNA, BioType.RNA):
                    len_str = f"{raw_len} bp"
                elif bio_type == BioType.PROTEIN:
                    len_str = f"{raw_len} aa"
                else:
                    len_str = str(raw_len)
            else:
                len_str = "N/A"

            print(
                "{:<12} {:<10} {:<10} {:<10} {:<8} {:<10} {:<10} {}".format(
                    name,
                    str(info.get("datatype", "")),
                    str(bio_type),
                    str(info.get("strand", "N/A")),
                    str(info.get("frame", "N/A")),
                    len_str,
                    str(info.get("address", "")),
                    str(info.get("value", ""))
                )
            )


if __name__ == "__main__":
    st = SymbolTable()

    st.insert("dna", "sequence", "ATGCGTACC", bio_type=BioType.DNA, strand=Strand.FIVE_TO_THREE, frame=0, length=9)
    st.insert("rna", "sequence", bio_type=BioType.RNA, strand=Strand.FIVE_TO_THREE, frame=0, length=9)
    st.insert("protein", "protein", bio_type=BioType.PROTEIN, strand=Strand.NA, frame="N/A", length=3)
    st.insert("gcvalue", "float", bio_type=BioType.FLOAT, strand=Strand.NA, frame="N/A", length=None)

    st.display()