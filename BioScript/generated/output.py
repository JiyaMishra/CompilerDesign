import sys
import os

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from runtime.bioscript_runtime import *

dna = create_sequence("ATGCGTACC")
comp = complement(dna)
revcomp = reverse(comp)
gcval = gc_content(revcomp)
print("revcomp =", revcomp)
print("gcval =", gcval)