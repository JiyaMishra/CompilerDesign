import os
import sys
import json
import io
import re
import contextlib
from dataclasses import dataclass, field
from typing import List, Optional, Any, Dict

# Ensure BioScript module directory is in path
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from parser import parser
from semantic import SemanticAnalyzer, BiologicalTypeError
from ir import IRGenerator
from codegen import CodeGenerator
from executor import Executor


BIOSCRIPT_SPECIFICATION = """
BioScript Domain-Specific Language (DSL) Specification:

1. STATEMENTS & GRAMMAR:
   - Sequence Declaration: sequence <name> = "<nucleotides>"
     Example: sequence dna = "ATGCGTACC"
   - FASTA Loading: load "<filename>" -> <target_var>
     Example: load "examples/gene.fasta" -> dna
   - Transcription: transcribe <source_var> -> <target_var>
     Example: transcribe dna -> rna
   - Translation: translate <source_var> -> <target_var>
     Example: translate rna -> protein
   - Reverse: reverse <source_var> -> <target_var>
     Example: reverse dna -> rev
   - Complement: complement <source_var> -> <target_var>
     Example: complement dna -> comp
   - GC Content: gc <source_var> -> <target_var>
     Example: gc dna -> gcvalue
   - Print: print <var_name>
     Example: print protein

2. BIOLOGICAL DOMAIN INVARIANTS (Enforced by Compiler Semantic Analyzer):
   - Nucleotide alphabets: DNA sequences only allow A, C, G, T. RNA sequences only allow A, C, G, U. Never mix T and U in one sequence.
   - Central Dogma restrictions:
     * Transcription only applies to DNA sequences (never RNA or Protein).
     * Translation only applies to nucleic acid sequences (DNA or RNA, never Protein).
     * Complement and GC content only apply to nucleic acids (never Protein).
   - Antiparallel Strand Polarity:
     * Natural sequences default to 5'->3' orientation.
     * 'complement' or 'reverse' invert strand direction to 3'->5'.
     * Ribosomal translation strictly requires a 5'->3' sense strand! A 3'->5' strand cannot be translated directly.
     * To get a 5'->3' reverse complement from a 5'->3' sequence, perform BOTH complement and reverse (e.g. complement dna -> comp; reverse comp -> revcomp).
   - Reading Frame & Codon Completeness:
     * Translation requires nucleotide sequence length to be an exact multiple of 3 (triplet codons).
   - Variables:
     * All variables must be declared or loaded before reference. No undefined variables.

3. OUTPUT CONSTRAINTS:
   - Emit ONLY raw BioScript statements. No explanations, markdown wrappers, or extra code.
"""


@dataclass
class ValidationResult:
    is_valid: bool
    stage: Optional[str] = None  # "syntax", "semantic", "biological"
    error_type: Optional[str] = None
    error_message: Optional[str] = None
    ast: Any = None
    symbol_table: Any = None


class CompilerValidator:
    """Validates candidate BioScript code using the Lexer, Parser, and Semantic Analyzer."""

    def __init__(self):
        self.analyzer = SemanticAnalyzer()

    def validate(self, code: str) -> ValidationResult:
        code_str = code.strip()
        if not code_str:
            return ValidationResult(
                is_valid=False,
                stage="syntax",
                error_type="EmptyCodeError",
                error_message="Received empty code snippet."
            )

        # 1. Lexical and Syntactic validation via PLY
        stdout_capture = io.StringIO()
        stderr_capture = io.StringIO()
        ast = None

        with contextlib.redirect_stdout(stdout_capture), contextlib.redirect_stderr(stderr_capture):
            try:
                ast = parser.parse(code_str)
            except Exception as e:
                return ValidationResult(
                    is_valid=False,
                    stage="syntax",
                    error_type=type(e).__name__,
                    error_message=f"Parser exception: {str(e)}"
                )

        captured_output = (stdout_capture.getvalue() + stderr_capture.getvalue()).strip()

        if ast is None or "Syntax error" in captured_output or "Illegal character" in captured_output:
            err_msg = captured_output if captured_output else "Syntax error: code could not be parsed into a valid BioScript AST."
            return ValidationResult(
                is_valid=False,
                stage="syntax",
                error_type="SyntaxError",
                error_message=err_msg
            )

        # 2. Semantic & Biological Invariant validation
        analyzer = SemanticAnalyzer()
        try:
            symbol_table = analyzer.analyze(ast)
        except BiologicalTypeError as e:
            return ValidationResult(
                is_valid=False,
                stage="biological",
                error_type="BiologicalTypeError",
                error_message=str(e),
                ast=ast
            )
        except Exception as e:
            return ValidationResult(
                is_valid=False,
                stage="semantic",
                error_type=type(e).__name__,
                error_message=str(e),
                ast=ast
            )

        return ValidationResult(
            is_valid=True,
            stage=None,
            error_type=None,
            error_message=None,
            ast=ast,
            symbol_table=symbol_table
        )


@dataclass
class RepairStep:
    attempt: int
    candidate_code: str
    is_valid: bool
    error_stage: Optional[str] = None
    error_type: Optional[str] = None
    error_message: Optional[str] = None
    repair_prompt: Optional[str] = None


@dataclass
class RepairResult:
    success: bool
    final_code: str
    total_attempts: int
    history: List[RepairStep] = field(default_factory=list)
    error: Optional[str] = None
    ast: Any = None
    symbol_table: Any = None


class BaseLLMClient:
    """Abstract interface for LLM providers."""
    def generate(self, prompt: str, system_prompt: str = "") -> str:
        raise NotImplementedError


class GeminiLLMClient(BaseLLMClient):
    """Google Gemini API client using standard library urllib."""

    def __init__(self, api_key: Optional[str] = None, model: str = "gemini-1.5-flash"):
        self.api_key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not self.api_key:
            raise ValueError("Gemini API key not provided and not found in GEMINI_API_KEY/GOOGLE_API_KEY env vars.")
        self.model = model

    def generate(self, prompt: str, system_prompt: str = "") -> str:
        import urllib.request
        import urllib.error

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent?key={self.api_key}"
        
        contents = []
        if system_prompt:
            contents.append({
                "role": "user",
                "parts": [{"text": f"[System Context / Instructions]\n{system_prompt}"}]
            })
            contents.append({
                "role": "model",
                "parts": [{"text": "Understood. I will strictly generate valid BioScript code conforming to these domain and grammar rules."}]
            })

        contents.append({
            "role": "user",
            "parts": [{"text": prompt}]
        })

        payload = {
            "contents": contents,
            "generationConfig": {
                "temperature": 0.1,
                "topP": 0.95
            }
        }

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )

        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                return text
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8")
            raise RuntimeError(f"Gemini API request failed with HTTP {e.code}: {err_body}")
        except Exception as e:
            raise RuntimeError(f"Gemini API request error: {str(e)}")


class OpenAILLMClient(BaseLLMClient):
    """OpenAI API client using standard library urllib."""

    def __init__(self, api_key: Optional[str] = None, model: str = "gpt-4o-mini"):
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        if not self.api_key:
            raise ValueError("OpenAI API key not provided and not found in OPENAI_API_KEY env var.")
        self.model = model

    def generate(self, prompt: str, system_prompt: str = "") -> str:
        import urllib.request
        import urllib.error

        url = "https://api.openai.com/v1/chat/completions"
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.1
        }

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}"
            }
        )

        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8")
            raise RuntimeError(f"OpenAI API request failed with HTTP {e.code}: {err_body}")
        except Exception as e:
            raise RuntimeError(f"OpenAI API request error: {str(e)}")


class MockLLMClient(BaseLLMClient):
    """
    Deterministic mock LLM client for headless testing, CI/CD,
    and patent validation demonstrations of the closed-loop auto-repair mechanism.
    """

    def __init__(self, responses: Optional[List[str]] = None, scenario: Optional[str] = None):
        self.responses = list(responses) if responses else []
        self.scenario = scenario
        self.call_count = 0
        self.prompts_received = []

    def generate(self, prompt: str, system_prompt: str = "") -> str:
        self.call_count += 1
        self.prompts_received.append(prompt)

        # 1. Custom response list provided
        if self.responses:
            idx = min(self.call_count - 1, len(self.responses) - 1)
            return self.responses[idx]

        # 2. Predefined patent validation scenarios
        if self.scenario == "strand_polarity_repair":
            # Attempt 1: Naive translation of reversed strand (violates 3'->5' rule)
            # Attempt 2: Repaired by performing reverse complement (both complement & reverse)
            if self.call_count == 1:
                return '''
sequence gene = "ATGCGTACC"
reverse gene -> rev
translate rev -> protein
print protein
'''
            else:
                return '''
sequence gene = "ATGCGTACC"
complement gene -> comp
reverse comp -> revcomp
translate revcomp -> protein
print protein
'''

        elif self.scenario == "syntax_repair":
            # Attempt 1: Invalid syntax (Python-style assignment)
            # Attempt 2: Repaired BioScript syntax
            if self.call_count == 1:
                return 'gene = "ATGCGTACC"\nprint(gene)'
            else:
                return 'sequence gene = "ATGCGTACC"\nprint gene'

        elif self.scenario == "reading_frame_repair":
            # Attempt 1: Length not multiple of 3 (7 bp)
            # Attempt 2: Repaired length (9 bp)
            if self.call_count == 1:
                return '''
sequence dna = "ATGCGTA"
translate dna -> protein
print protein
'''
            else:
                return '''
sequence dna = "ATGCGTACC"
translate dna -> protein
print protein
'''

        elif self.scenario == "undefined_variable_repair":
            # Attempt 1: Uses undeclared variable
            # Attempt 2: Declares variable first
            if self.call_count == 1:
                return '''
transcribe dna -> rna
print rna
'''
            else:
                return '''
sequence dna = "ATGCGTACC"
transcribe dna -> rna
print rna
'''

        elif self.scenario == "central_dogma_repair":
            # Attempt 1: Translates protein
            # Attempt 2: Corrects to translate RNA
            if self.call_count == 1:
                return '''
sequence dna = "ATGCGTACC"
transcribe dna -> rna
translate rna -> protein
translate protein -> bad_prot
print protein
'''
            else:
                return '''
sequence dna = "ATGCGTACC"
transcribe dna -> rna
translate rna -> protein
print protein
'''

        # Default fallback: translate plain English request intelligently
        lower = prompt.lower()
        if "reverse complement" in lower and "gc" in lower:
            return '''
sequence dna = "ATGCGTACC"
complement dna -> comp
reverse comp -> revcomp
gc revcomp -> gcval
print revcomp
print gcval
'''
        elif "fasta" in lower or "gene.fasta" in lower:
            return '''
load "examples/gene.fasta" -> dna
transcribe dna -> rna
translate dna -> protein
print protein
'''
        elif "transcribe" in lower and "translate" in lower:
            return '''
sequence dna = "ATGCGTACC"
transcribe dna -> rna
translate rna -> protein
print protein
'''
        else:
            return '''
sequence dna = "ATGCGTACC"
transcribe dna -> rna
print rna
'''


def get_default_llm_client() -> BaseLLMClient:
    """Auto-detect available LLM provider or fallback to interactive/mock client."""
    if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"):
        return GeminiLLMClient()
    elif os.getenv("OPENAI_API_KEY"):
        return OpenAILLMClient()
    else:
        return MockLLMClient()


class AutoRepairEngine:
    """
    Closed-Loop Compiler-in-the-Loop Auto-Repair Engine.
    
    Coordinates the feedback cycle:
      User Request -> LLM Proposes BioScript -> PLY Parser & Semantic Analyzer
                   -> Compiler Error Caught -> Auto-Repair Feedback to LLM
                   -> Validated Clean BioScript Output.
    """

    def __init__(
        self,
        validator: Optional[CompilerValidator] = None,
        client: Optional[BaseLLMClient] = None,
        max_retries: int = 3,
        verbose: bool = True
    ):
        self.validator = validator or CompilerValidator()
        self.client = client or get_default_llm_client()
        self.max_retries = max_retries
        self.verbose = verbose

    @staticmethod
    def extract_code(raw_llm_text: str) -> str:
        """Extract clean BioScript code from LLM responses, stripping code fences."""
        text = raw_llm_text.strip()

        # Check for markdown code fences: ```bioscript ... ``` or ``` ... ```
        code_block_match = re.search(r"```(?:bioscript|python)?\s*([\s\S]*?)```", text, re.IGNORECASE)
        if code_block_match:
            text = code_block_match.group(1).strip()

        # Remove stray markdown backticks or commentary lines starting with # or //
        cleaned_lines = []
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("```"):
                continue
            cleaned_lines.append(line)

        return "\n".join(cleaned_lines).strip()

    def build_initial_prompt(self, natural_language_request: str) -> str:
        return f"""User Request:
"{natural_language_request}"

Translate the above biological analysis request into valid BioScript code.
Ensure:
1. Strict adherence to BioScript syntax.
2. Proper variable declarations before use.
3. Observance of biological invariants (Watson-Crick complement polarity, codon lengths divisible by 3, Central Dogma rules).

Return ONLY the raw BioScript statements:"""

    def build_repair_prompt(
        self,
        natural_language_request: str,
        failing_code: str,
        val_result: ValidationResult
    ) -> str:
        return f"""[COMPILER VERIFICATION FAILURE]
The previously generated BioScript code failed compiler verification.

Failing Stage: {val_result.stage.upper() if val_result.stage else 'UNKNOWN'}
Error Class:   {val_result.error_type}
Compiler Diagnostics:
"{val_result.error_message}"

Rejected Candidate Code:
----------------------------------------
{failing_code}
----------------------------------------

Required Action:
Repair the BioScript code to completely resolve the compiler error while fulfilling the original user request:
"{natural_language_request}"

Domain Rules to keep in mind:
- If reading frame/length error: Ensure sequence length is divisible by 3 before translating.
- If 3'->5' strand error: Antiparallel complement or reverse produces a 3'->5' strand. Reverse complement (complement + reverse) is required before translation.
- If variable undeclared: Declare it with 'sequence' or load it before use.
- If Central Dogma violation: Do not transcribe or complement protein.

Return ONLY the corrected, valid BioScript statements:"""

    def generate_and_repair(self, natural_language_request: str) -> RepairResult:
        """Executes the closed-loop generation and compiler repair cycle."""
        if self.verbose:
            print("\n=======================================================")
            print("  BIOSCRIPT LLM-IN-THE-LOOP AUTO-REPAIR COMPILER")
            print("=======================================================")
            print(f"Goal: \"{natural_language_request}\"\n")

        history: List[RepairStep] = []
        current_prompt = self.build_initial_prompt(natural_language_request)
        system_prompt = BIOSCRIPT_SPECIFICATION

        for attempt in range(1, self.max_retries + 1):
            if self.verbose:
                print(f"--- Attempt {attempt} of {self.max_retries} ---")
                print("Querying LLM for candidate BioScript...")

            raw_response = self.client.generate(current_prompt, system_prompt=system_prompt)
            candidate_code = self.extract_code(raw_response)

            if self.verbose:
                print("Candidate BioScript:")
                for line in candidate_code.splitlines():
                    print(f"  | {line}")

            # Run through compiler validation
            val_result = self.validator.validate(candidate_code)

            if val_result.is_valid:
                if self.verbose:
                    print("\n[COMPILER STATUS: VERIFIED CLEAN]")
                    print(f"Successfully compiled and validated on Attempt {attempt}!")
                    print("=======================================================\n")

                step = RepairStep(
                    attempt=attempt,
                    candidate_code=candidate_code,
                    is_valid=True
                )
                history.append(step)

                return RepairResult(
                    success=True,
                    final_code=candidate_code,
                    total_attempts=attempt,
                    history=history,
                    ast=val_result.ast,
                    symbol_table=val_result.symbol_table
                )
            else:
                if self.verbose:
                    print(f"\n[COMPILER STATUS: REJECTED - {val_result.stage.upper()}]")
                    print(f"Error ({val_result.error_type}): {val_result.error_message}")
                    print("Sending compiler diagnostic feedback to LLM for auto-repair...\n")

                repair_prompt = self.build_repair_prompt(
                    natural_language_request,
                    candidate_code,
                    val_result
                )

                step = RepairStep(
                    attempt=attempt,
                    candidate_code=candidate_code,
                    is_valid=False,
                    error_stage=val_result.stage,
                    error_type=val_result.error_type,
                    error_message=val_result.error_message,
                    repair_prompt=repair_prompt
                )
                history.append(step)

                # Feed compiler diagnostics back into the loop
                current_prompt = repair_prompt

        # Exhausted retries
        if self.verbose:
            print("\n[COMPILER STATUS: RETRIES EXHAUSTED]")
            print(f"Failed to converge on clean BioScript within {self.max_retries} attempts.")
            print("=======================================================\n")

        last_error = history[-1].error_message if history else "Unknown failure"
        return RepairResult(
            success=False,
            final_code=candidate_code if history else "",
            total_attempts=self.max_retries,
            history=history,
            error=last_error
        )

    def compile_and_execute(self, repair_result: RepairResult, target: str = "python") -> bool:
        """Takes a verified RepairResult and runs it through IR -> Codegen (Python and/or Lab)."""
        if not repair_result.success or repair_result.ast is None:
            print("Cannot execute: BioScript code is not cleanly verified.")
            return False

        ast = repair_result.ast

        print("\n--- Phase 4: Intermediate Representation ---")
        ir = IRGenerator()
        ir.generate(ast)
        ir.display()

        if target in ("python", "both"):
            print("\n--- Phase 5: Python Code Generation ---")
            generator = CodeGenerator()
            generator.generate(ast)
            generator.save()

            print("\n--- Phase 6: Runtime Execution ---")
            executor = Executor()
            executor.execute()

        if target in ("lab", "both"):
            from lab_codegen import LabCodeGenerator
            print("\n--- Physical Backend: Lab-Automation Codegen ---")
            lab_gen = LabCodeGenerator()
            lab_gen.generate(ast)
            lab_gen.display()
            lab_gen.save()

        return True


if __name__ == "__main__":
    import argparse

    parser_cli = argparse.ArgumentParser(description="BioScript LLM-in-the-Loop Auto-Repair")
    parser_cli.add_argument(
        "request",
        nargs="?",
        default="get the reverse complement of this gene and check its GC content",
        help="Natural language instruction for the BioScript compiler"
    )
    parser_cli.add_argument(
        "--retries",
        type=int,
        default=3,
        help="Maximum auto-repair retries"
    )
    parser_cli.add_argument(
        "--execute",
        action="store_true",
        default=True,
        help="Execute generated code upon successful verification"
    )

    args = parser_cli.parse_args()

    engine = AutoRepairEngine(max_retries=args.retries)
    result = engine.generate_and_repair(args.request)

    if result.success and args.execute:
        engine.compile_and_execute(result)
