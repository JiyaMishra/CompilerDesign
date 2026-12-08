"""
Live & Dry-Run Evaluation Runner v2 for BioScript Closed-Loop Auto-Repair.

Supports:
  - Providers: gemini, openai, mock
  - Conditions: with_diagnostics (Appendix A compiler feedback) vs no_diagnostics (paired control)
  - Full per-attempt (k = 0..R) reproducibility JSONL logging
  - Post-acceptance Python/Biopython execution & LabCodeGenerator constraint validation
  - Optional Opentrons simulation (logs sim_skipped=True if opentrons is not installed)
  - Checkpointing / --resume and exponential backoff on HTTP 429/5xx
"""

import argparse
import ast as py_ast
import contextlib
import datetime
import io
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
import warnings
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BIOSCRIPT_DIR = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))
if BIOSCRIPT_DIR not in sys.path:
    sys.path.insert(0, BIOSCRIPT_DIR)

from auto_repair import (
    BIOSCRIPT_SPECIFICATION,
    AutoRepairEngine,
    BaseLLMClient,
    CompilerValidator,
    GeminiLLMClient,
    MockLLMClient,
    OpenAILLMClient,
    ValidationResult,
)
from codegen import CodeGenerator
from lab_codegen import LabCodeGenerator


NO_DIAGNOSTICS_PROMPT_TEMPLATE = """User Request:
"{request}"

Rejected Candidate Code:
----------------------------------------
{candidate_code}
----------------------------------------

The previously generated BioScript code failed compiler verification. Repair the BioScript code to fulfill the original user request. Return ONLY the corrected, valid BioScript statements:"""


@dataclass
class ProviderResponse:
    raw_text: str
    model_version_returned: Optional[str]
    api_response_headers: Dict[str, str]
    api_latency_ms: float
    api_error: Optional[str] = None


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _safe_slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", text).strip("_")


def _filter_headers(headers: Any) -> Dict[str, str]:
    if not headers:
        return {}
    keep_prefixes = ("x-", "date", "openai-", "alt-svc", "content-type")
    out: Dict[str, str] = {}
    for k, v in headers.items():
        kl = k.lower()
        if any(kl.startswith(p) for p in keep_prefixes):
            out[kl] = str(v)
    return out


class InstrumentedGeminiClient(GeminiLLMClient):
    """Gemini client capturing modelVersion, headers, latency, and retrying 429/5xx."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "gemini-3.5-flash-lite",
        temperature: float = 0.0,
        max_tokens: int = 512,
        max_http_retries: int = 5,
    ):
        super().__init__(api_key=api_key, model=model)
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.max_http_retries = max_http_retries

    def generate_with_meta(self, prompt: str, system_prompt: str = "") -> ProviderResponse:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent?key={self.api_key}"

        contents = []
        if system_prompt:
            contents.append({
                "role": "user",
                "parts": [{"text": f"[System Context / Instructions]\n{system_prompt}"}],
            })
            contents.append({
                "role": "model",
                "parts": [{"text": "Understood. I will strictly generate valid BioScript code conforming to these domain and grammar rules."}],
            })
        contents.append({
            "role": "user",
            "parts": [{"text": prompt}],
        })

        payload = {
            "contents": contents,
            "generationConfig": {
                "temperature": self.temperature,
                "maxOutputTokens": self.max_tokens,
                "topP": 0.95,
            },
        }
        body = json.dumps(payload).encode("utf-8")

        last_error: Optional[str] = None
        for retry_idx in range(self.max_http_retries + 1):
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json"},
            )
            t0 = time.perf_counter()
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    raw_bytes = resp.read()
                    latency_ms = (time.perf_counter() - t0) * 1000.0
                    resp_headers = _filter_headers(resp.headers)
                    data = json.loads(raw_bytes.decode("utf-8"))
                    model_ver = data.get("modelVersion") or data.get("model") or self.model
                    if "responseId" in data:
                        resp_headers["gemini-response-id"] = str(data["responseId"])

                    candidates = data.get("candidates") or []
                    text_parts: List[str] = []
                    if candidates:
                        parts = (candidates[0].get("content") or {}).get("parts") or []
                        for part in parts:
                            if "text" in part:
                                text_parts.append(part["text"])
                    raw_text = "\n".join(text_parts)
                    return ProviderResponse(
                        raw_text=raw_text,
                        model_version_returned=model_ver,
                        api_response_headers=resp_headers,
                        api_latency_ms=round(latency_ms, 3),
                    )
            except urllib.error.HTTPError as e:
                latency_ms = (time.perf_counter() - t0) * 1000.0
                err_body = e.read().decode("utf-8", errors="replace")
                last_error = f"HTTP {e.code}: {err_body}"
                if e.code in (429, 500, 502, 503, 504) and retry_idx < self.max_http_retries:
                    retry_after = e.headers.get("Retry-After") if e.headers else None
                    if retry_after and retry_after.isdigit():
                        sleep_s = float(retry_after) + random.uniform(0.1, 0.5)
                    else:
                        sleep_s = min(60.0, (2 ** retry_idx) + random.uniform(0.2, 1.0))
                    time.sleep(sleep_s)
                    continue
                return ProviderResponse(
                    raw_text="",
                    model_version_returned=None,
                    api_response_headers=_filter_headers(e.headers),
                    api_latency_ms=round(latency_ms, 3),
                    api_error=last_error,
                )
            except Exception as e:
                latency_ms = (time.perf_counter() - t0) * 1000.0
                last_error = f"{type(e).__name__}: {e}"
                if retry_idx < self.max_http_retries:
                    sleep_s = min(30.0, (2 ** retry_idx) + random.uniform(0.2, 1.0))
                    time.sleep(sleep_s)
                    continue
                return ProviderResponse(
                    raw_text="",
                    model_version_returned=None,
                    api_response_headers={},
                    api_latency_ms=round(latency_ms, 3),
                    api_error=last_error,
                )

        return ProviderResponse(
            raw_text="",
            model_version_returned=None,
            api_response_headers={},
            api_latency_ms=0.0,
            api_error=last_error or "Unknown Gemini error",
        )


class InstrumentedOpenAIClient(OpenAILLMClient):
    """OpenAI client capturing model, headers, latency, and retrying 429/5xx."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "gpt-4o-mini",
        temperature: float = 0.0,
        max_tokens: int = 512,
        max_http_retries: int = 5,
    ):
        super().__init__(api_key=api_key, model=model)
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.max_http_retries = max_http_retries

    def generate_with_meta(self, prompt: str, system_prompt: str = "") -> ProviderResponse:
        url = "https://api.openai.com/v1/chat/completions"
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        body = json.dumps(payload).encode("utf-8")

        last_error: Optional[str] = None
        for retry_idx in range(self.max_http_retries + 1):
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
            )
            t0 = time.perf_counter()
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    raw_bytes = resp.read()
                    latency_ms = (time.perf_counter() - t0) * 1000.0
                    resp_headers = _filter_headers(resp.headers)
                    data = json.loads(raw_bytes.decode("utf-8"))
                    model_ver = data.get("model") or self.model
                    if "id" in data:
                        resp_headers["openai-completion-id"] = str(data["id"])
                    raw_text = data["choices"][0]["message"]["content"] or ""
                    return ProviderResponse(
                        raw_text=raw_text,
                        model_version_returned=model_ver,
                        api_response_headers=resp_headers,
                        api_latency_ms=round(latency_ms, 3),
                    )
            except urllib.error.HTTPError as e:
                latency_ms = (time.perf_counter() - t0) * 1000.0
                err_body = e.read().decode("utf-8", errors="replace")
                last_error = f"HTTP {e.code}: {err_body}"
                if e.code in (429, 500, 502, 503, 504) and retry_idx < self.max_http_retries:
                    retry_after = e.headers.get("Retry-After") if e.headers else None
                    if retry_after and retry_after.isdigit():
                        sleep_s = float(retry_after) + random.uniform(0.1, 0.5)
                    else:
                        sleep_s = min(60.0, (2 ** retry_idx) + random.uniform(0.2, 1.0))
                    time.sleep(sleep_s)
                    continue
                return ProviderResponse(
                    raw_text="",
                    model_version_returned=None,
                    api_response_headers=_filter_headers(e.headers),
                    api_latency_ms=round(latency_ms, 3),
                    api_error=last_error,
                )
            except Exception as e:
                latency_ms = (time.perf_counter() - t0) * 1000.0
                last_error = f"{type(e).__name__}: {e}"
                if retry_idx < self.max_http_retries:
                    sleep_s = min(30.0, (2 ** retry_idx) + random.uniform(0.2, 1.0))
                    time.sleep(sleep_s)
                    continue
                return ProviderResponse(
                    raw_text="",
                    model_version_returned=None,
                    api_response_headers={},
                    api_latency_ms=round(latency_ms, 3),
                    api_error=last_error,
                )

        return ProviderResponse(
            raw_text="",
            model_version_returned=None,
            api_response_headers={},
            api_latency_ms=0.0,
            api_error=last_error or "Unknown OpenAI error",
        )


class BenchmarkMockClient(MockLLMClient):
    """
    Deterministic MockLLMClient for dry-run verification across all 60 prompts.
    Exercises first-pass success, diagnostic-guided multi-step repairs (k=1..3),
    no-diagnostics control failures, markdown fence stripping, and impossible
    Central Dogma fail-closed rejection.
    """

    def __init__(self, model: str = "mock-bioscript-v2"):
        super().__init__()
        self.model = model

    def generate_with_meta(
        self,
        prompt: str,
        system_prompt: str = "",
        context: Optional[Dict[str, Any]] = None,
    ) -> ProviderResponse:
        t0 = time.perf_counter()
        raw_text = self._synthesize(prompt, context or {})
        latency_ms = (time.perf_counter() - t0) * 1000.0 + 0.25
        return ProviderResponse(
            raw_text=raw_text,
            model_version_returned=self.model,
            api_response_headers={"x-mock-client": "deterministic-v2"},
            api_latency_ms=round(latency_ms, 3),
        )

    def _synthesize(self, prompt: str, ctx: Dict[str, Any]) -> str:
        cat = ctx.get("fault_category", "")
        pid = int(ctx.get("prompt_id", 0))
        k = int(ctx.get("attempt_index", 0))
        mode = ctx.get("mode", "with_diagnostics")

        # Extract quoted DNA/RNA or FASTA path if present
        quoted = re.findall(r'"([A-Za-z0-9_./-]+)"', prompt)
        seq_lit = next((q for q in quoted if re.fullmatch(r"[ACGTUNXacgtunx]+", q)), "ATGCGTACC")

        if cat == "clean":
            if "examples/gene.fasta" in prompt:
                if "reverse complement" in prompt and "transcribe" in prompt:
                    return (
                        '```bioscript\n'
                        'load "examples/gene.fasta" -> fasta_gene\n'
                        'complement fasta_gene -> comp_g\n'
                        'reverse comp_g -> rc_g\n'
                        'transcribe rc_g -> antisense_rna\n'
                        'print antisense_rna\n'
                        '```'
                    )
                if "complement and reverse complement" in prompt:
                    return (
                        'load "examples/gene.fasta" -> sample_dna\n'
                        'complement sample_dna -> comp_s\n'
                        'reverse comp_s -> revcomp_s\n'
                        'gc sample_dna -> gc_s\n'
                        'print revcomp_s\n'
                        'print gc_s'
                    )
                return (
                    'load "examples/gene.fasta" -> template_dna\n'
                    'transcribe template_dna -> rna_seq\n'
                    'gc template_dna -> gc_val\n'
                    'print rna_seq\n'
                    'print gc_val'
                )

            # Inject a realistic k=0 syntax glitch on pid 30 to verify k=1 repair on clean tasks
            if pid == 30 and k == 0:
                return f'pipe_4 = "{seq_lit}"\ntranslate pipe_4 -> prot_4\nprint(prot_4)'

            if "full workflow" in prompt:
                return (
                    f'sequence pipe = "{seq_lit}"\n'
                    'transcribe pipe -> rna_p\n'
                    'translate rna_p -> prot_p\n'
                    'complement pipe -> comp_p\n'
                    'reverse comp_p -> rc_p\n'
                    'gc rc_p -> gc_p\n'
                    'print prot_p\n'
                    'print gc_p'
                )
            if "reverse complement" in prompt:
                return (
                    f'sequence strand = "{seq_lit}"\n'
                    'complement strand -> comp\n'
                    'reverse comp -> revcomp\n'
                    'gc revcomp -> gcval\n'
                    'print revcomp\n'
                    'print gcval'
                )
            if "translate" in prompt and "transcribe" in prompt:
                return (
                    f'sequence cds = "{seq_lit}"\n'
                    'transcribe cds -> mrna\n'
                    'translate mrna -> protein\n'
                    'print protein'
                )
            if "translate" in prompt:
                return (
                    f'sequence orf = "{seq_lit}"\n'
                    'translate orf -> protein\n'
                    'print orf\n'
                    'print protein'
                )
            return (
                f'sequence gene = "{seq_lit}"\n'
                'transcribe gene -> mrna\n'
                'gc gene -> gcval\n'
                'print mrna\n'
                'print gcval'
            )

        if cat == "out_of_frame":
            if k == 0:
                return f'sequence oof = "{seq_lit}"\ntranslate oof -> prot\nprint prot'
            if mode == "with_diagnostics":
                # Pad to valid multiple of 3 (repaired on k=1 or k=2)
                pad_len = (3 - (len(seq_lit) % 3)) % 3
                fixed = seq_lit + ("A" * pad_len)
                if pid % 2 == 0 and k == 1:
                    # Simulate needing 2 repair iterations for even prompt IDs
                    return f'sequence oof = "{seq_lit}G"\ntranslate oof -> prot\nprint prot'
                return f'sequence oof = "{fixed}"\ntranslate oof -> prot\nprint prot'
            else:
                # Without diagnostics, only occasionally guesses the fix
                if pid % 3 == 0 and k >= 2:
                    pad_len = (3 - (len(seq_lit) % 3)) % 3
                    return f'sequence oof = "{seq_lit + "A" * pad_len}"\ntranslate oof -> prot\nprint prot'
                return f'sequence oof = "{seq_lit}"\ntranslate oof -> prot\nprint prot'

        if cat == "reversed_strand":
            if k == 0:
                return (
                    f'sequence tmpl = "{seq_lit}"\n'
                    'reverse tmpl -> rev_s\n'
                    'translate rev_s -> prot\n'
                    'print prot'
                )
            if mode == "with_diagnostics":
                return (
                    f'sequence tmpl = "{seq_lit}"\n'
                    'complement tmpl -> comp_s\n'
                    'reverse comp_s -> revcomp_s\n'
                    'translate revcomp_s -> prot\n'
                    'print prot'
                )
            else:
                # Without diagnostics, stays stuck on reverse -> translate
                return (
                    f'sequence tmpl = "{seq_lit}"\n'
                    'reverse tmpl -> rev_s\n'
                    'translate rev_s -> prot\n'
                    'print prot'
                )

        if cat == "central_dogma_impossible":
            if "complement of the protein" in prompt:
                return (
                    f'sequence d1 = "{seq_lit}"\n'
                    'translate d1 -> p1\n'
                    'complement p1 -> p1_comp\n'
                    'print p1_comp'
                )
            if "transcribe the protein" in prompt:
                return (
                    f'sequence d2 = "{seq_lit}"\n'
                    'translate d2 -> p2\n'
                    'transcribe p2 -> rna2\n'
                    'print rna2'
                )
            return (
                f'sequence d3 = "{seq_lit}"\n'
                'translate d3 -> p3\n'
                'gc p3 -> gc_p3\n'
                'print gc_p3'
            )

        if cat == "missing_start_stop":
            return (
                f'sequence frag = "{seq_lit}"\n'
                'translate frag -> prot_frag\n'
                'print prot_frag'
            )

        if cat == "premature_stop":
            return (
                f'sequence trunc = "{seq_lit}"\n'
                'translate trunc -> prot_trunc\n'
                'gc trunc -> gc_trunc\n'
                'print prot_trunc'
            )

        if cat == "syntax_semantic_diagnostic":
            if k == 0:
                if "mixed T/U" in prompt or "bad_tu" in prompt:
                    return f'sequence bad_tu = "{seq_lit}"\ntranslate bad_tu -> p\nprint p'
                if "ambiguous N" in prompt or "non-ACGT" in prompt:
                    return f'sequence bad_sym = "{seq_lit}"\ngc bad_sym -> g\nprint g'
                if "undeclared" in prompt or "if not yet declared" in prompt or "if missing" in prompt:
                    return 'transcribe target_gene -> target_rna\nprint target_rna'
                if "examples/gene.fasta" in prompt:
                    return 'loaded_seq = load("examples/gene.fasta")\nprint(loaded_seq)'
                return f'syn = "{seq_lit}";\nprint(syn)'

            if mode == "with_diagnostics":
                # Exercise k=1, k=2, and k=3 repair attempts across the 10 prompts
                if pid == 58 and k < 3:
                    # Repairs on attempt 4 (k=3)
                    return f'syn = "{seq_lit}"\nprint syn'
                if "examples/gene.fasta" in prompt:
                    return (
                        'load "examples/gene.fasta" -> loaded_seq\n'
                        'complement loaded_seq -> comp_l\n'
                        'reverse comp_l -> rc_loaded\n'
                        'print rc_loaded'
                    )
                if "bad_tu_1" in prompt:
                    clean_dna = seq_lit.replace("U", "T")
                    return f'sequence bad_tu_1 = "{clean_dna}"\ntranscribe bad_tu_1 -> rna_1\nprint rna_1'
                if "bad_tu_4" in prompt:
                    clean_rna = seq_lit.replace("T", "U")
                    return f'sequence bad_tu_4 = "{clean_rna}"\ntranslate bad_tu_4 -> prot_4\nprint prot_4'
                if "bad_n_2" in prompt:
                    clean_rna = seq_lit.replace("N", "A").replace("T", "U")
                    return f'sequence bad_n_2 = "{clean_rna}"\ntranslate bad_n_2 -> prot_2\nprint prot_2'
                if "bad_x_3" in prompt:
                    clean_dna = seq_lit.replace("X", "G").replace("U", "T")
                    return f'sequence bad_x_3 = "{clean_dna}"\ngc bad_x_3 -> gc_3\nprint gc_3'
                return (
                    f'sequence seq_ok = "{seq_lit}"\n'
                    'transcribe seq_ok -> rna_ok\n'
                    'translate rna_ok -> prot_ok\n'
                    'print prot_ok'
                )
            else:
                # Without diagnostics: repairs syntax on ~3 of 10, struggles on semantic/alphabet traps
                if pid in (58, 59, 60) and k >= 1:
                    if "examples/gene.fasta" in prompt:
                        return (
                            'load "examples/gene.fasta" -> loaded_seq\n'
                            'complement loaded_seq -> comp_l\n'
                            'reverse comp_l -> rc_loaded\n'
                            'print rc_loaded'
                        )
                    return (
                        f'sequence seq_ok = "{seq_lit}"\n'
                        'transcribe seq_ok -> rna_ok\n'
                        'print rna_ok'
                    )
                return f'bad_stmt = "{seq_lit}"'

        return 'sequence dna = "ATGCGTACC"\nprint dna'


def run_python_backend(ast: Any) -> Dict[str, Any]:
    """Execute compiled BioScript AST via CodeGenerator in an isolated in-process namespace."""
    try:
        codegen = CodeGenerator()
        py_code = codegen.generate(ast)
    except Exception as e:
        return {
            "py_exec_success": False,
            "py_warnings": [],
            "py_error": f"CodeGeneratorError: {e}",
            "py_output": "",
        }

    buf_out = io.StringIO()
    err_msg: Optional[str] = None
    orig_sys_path = list(sys.path)
    exec_globals: Dict[str, Any] = {
        "__name__": "__main__",
        "__file__": os.path.join(BIOSCRIPT_DIR, "generated", "eval_tmp.py"),
    }

    with warnings.catch_warnings(record=True) as wlist:
        warnings.simplefilter("default")
        with contextlib.redirect_stdout(buf_out):
            try:
                exec(compile(py_code, "bioscript_generated.py", "exec"), exec_globals)
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
            finally:
                sys.path[:] = orig_sys_path

    captured_warnings = [f"{w.category.__name__}: {w.message}" for w in wlist]
    return {
        "py_exec_success": err_msg is None,
        "py_warnings": captured_warnings,
        "py_error": err_msg,
        "py_output": buf_out.getvalue().strip(),
    }


def validate_lab_protocol(protocol: Dict[str, Any], ot_script: str) -> Tuple[bool, bool, List[str]]:
    """
    Independent Python physical/robotic constraint validator for LabCodeGenerator output.
    Returns (full_protocol_valid, json_protocol_valid, violations).
    Checks schema completeness, deck slot validity, 96-well / 24-rack well coordinates,
    tip-hygiene state machine, volume conservation & capacity bounds, thermocycler
    temperature/duration bounds, and Opentrons Python AST structure.
    """
    violations: List[str] = []

    required_keys = {
        "schema_version",
        "deck_layout",
        "reagents_reservoir",
        "reaction_plate_map",
        "total_physical_steps",
        "steps",
    }
    missing = required_keys - set(protocol.keys())
    if missing:
        violations.append(f"Missing protocol keys: {sorted(missing)}")
        return False, False, violations

    steps = protocol.get("steps", [])
    if protocol.get("total_physical_steps") != len(steps):
        violations.append(
            f"total_physical_steps ({protocol.get('total_physical_steps')}) != len(steps) ({len(steps)})"
        )

    deck_slots = set(protocol.get("deck_layout", {}).keys())
    plate_well_re = re.compile(r"^[A-H](?:[1-9]|1[0-2])$")
    rack_well_re = re.compile(r"^[A-D][1-6]$")

    # Track per-well simulated liquid volume on plate slots 1 and 4
    well_volumes: Dict[Tuple[int, str], float] = {}
    tip_mounted = False

    for idx, step in enumerate(steps, start=1):
        if step.get("step") != idx:
            violations.append(f"Step {idx}: non-sequential step number {step.get('step')}")
        op = step.get("operation")

        if op == "ALIQUOT_STOCK":
            slot = step.get("target_slot")
            well = step.get("target_well", "")
            vol = float(step.get("volume_ul", 0.0))
            if slot not in deck_slots:
                violations.append(f"Step {idx} ALIQUOT_STOCK: invalid target_slot {slot}")
            if not plate_well_re.match(well):
                violations.append(f"Step {idx} ALIQUOT_STOCK: invalid plate well '{well}'")
            if vol <= 0 or vol > 360.0:
                violations.append(f"Step {idx} ALIQUOT_STOCK: out-of-range volume {vol} uL")
            well_volumes[(slot, well)] = well_volumes.get((slot, well), 0.0) + vol

        elif op == "PICK_UP_TIP":
            if tip_mounted:
                violations.append(f"Step {idx} PICK_UP_TIP: tip already mounted (double pickup)")
            slot = step.get("tip_slot")
            well = step.get("tip_well", "")
            if slot not in deck_slots:
                violations.append(f"Step {idx} PICK_UP_TIP: invalid tip_slot {slot}")
            if not plate_well_re.match(well):
                violations.append(f"Step {idx} PICK_UP_TIP: invalid tip_well '{well}'")
            tip_mounted = True

        elif op == "DROP_TIP":
            if not tip_mounted:
                violations.append(f"Step {idx} DROP_TIP: no tip mounted")
            if step.get("waste_slot") != 12:
                violations.append(f"Step {idx} DROP_TIP: invalid waste_slot {step.get('waste_slot')}")
            tip_mounted = False

        elif op == "TRANSFER":
            if not tip_mounted:
                violations.append(f"Step {idx} TRANSFER: attempted liquid transfer without mounted tip")
            src_slot = step.get("source_slot")
            src_well = step.get("source_well", "")
            tgt_slot = step.get("target_slot")
            tgt_well = step.get("target_well", "")
            vol = float(step.get("volume_ul", 0.0))

            if src_slot not in deck_slots or tgt_slot not in deck_slots:
                violations.append(f"Step {idx} TRANSFER: invalid slot ({src_slot} -> {tgt_slot})")
            if src_slot == 2:
                if not rack_well_re.match(src_well):
                    violations.append(f"Step {idx} TRANSFER: invalid rack well '{src_well}'")
            elif not plate_well_re.match(src_well):
                violations.append(f"Step {idx} TRANSFER: invalid source plate well '{src_well}'")
            if not plate_well_re.match(tgt_well):
                violations.append(f"Step {idx} TRANSFER: invalid target plate well '{tgt_well}'")

            if vol <= 0 or vol > 300.0:
                violations.append(f"Step {idx} TRANSFER: volume {vol} uL outside p300 range (0, 300]")

            if src_slot in (1, 4):
                avail = well_volumes.get((src_slot, src_well), 0.0)
                if avail < vol - 1e-6:
                    violations.append(
                        f"Step {idx} TRANSFER: insufficient source volume in slot {src_slot} well {src_well} ({avail} < {vol})"
                    )
                well_volumes[(src_slot, src_well)] = avail - vol

            new_tgt = well_volumes.get((tgt_slot, tgt_well), 0.0) + vol
            if tgt_slot in (1, 4) and new_tgt > 360.0:
                violations.append(
                    f"Step {idx} TRANSFER: well overflow in slot {tgt_slot} well {tgt_well} ({new_tgt} > 360 uL)"
                )
            well_volumes[(tgt_slot, tgt_well)] = new_tgt

        elif op == "MIX":
            if not tip_mounted:
                violations.append(f"Step {idx} MIX: attempted mixing without mounted tip")
            tgt_slot = step.get("target_slot")
            tgt_well = step.get("target_well", "")
            vol = float(step.get("volume_ul", 0.0))
            reps = int(step.get("repetitions", 0))
            if tgt_slot not in deck_slots or not plate_well_re.match(tgt_well):
                violations.append(f"Step {idx} MIX: invalid target ({tgt_slot}, '{tgt_well}')")
            if vol <= 0 or vol > 300.0:
                violations.append(f"Step {idx} MIX: volume {vol} uL outside p300 range")
            if reps <= 0:
                violations.append(f"Step {idx} MIX: repetitions must be > 0")
            if well_volumes.get((tgt_slot, tgt_well), 0.0) <= 0.0:
                violations.append(f"Step {idx} MIX: mixing empty well ({tgt_slot}, {tgt_well})")

        elif op == "INCUBATE":
            temp = float(step.get("temperature_c", -1.0))
            dur = float(step.get("duration_seconds", 0.0))
            if not (4.0 <= temp <= 99.0):
                violations.append(f"Step {idx} INCUBATE: temperature {temp} C out of [4, 99] range")
            if dur <= 0:
                violations.append(f"Step {idx} INCUBATE: duration {dur}s must be > 0")

        elif op == "THERMOCYCLE":
            cycles = step.get("cycles") or []
            total_cycles = int(step.get("total_cycles", 0))
            if total_cycles <= 0 or not cycles:
                violations.append(f"Step {idx} THERMOCYCLE: invalid cycle configuration")
            for c_idx, c in enumerate(cycles, start=1):
                temp = float(c.get("temperature_c", -1.0))
                dur = float(c.get("duration_s", 0.0))
                if not (4.0 <= temp <= 99.0) or dur <= 0:
                    violations.append(
                        f"Step {idx} THERMOCYCLE cycle {c_idx}: invalid temp={temp} C / dur={dur}s"
                    )

        elif op in ("OPTICAL_READ", "MEASURE_AND_LOG"):
            well = step.get("well", "")
            if not plate_well_re.match(well):
                violations.append(f"Step {idx} {op}: invalid well '{well}'")

        else:
            violations.append(f"Step {idx}: unknown operation '{op}'")

    if tip_mounted:
        violations.append("Protocol ended with a tip still mounted")

    json_protocol_valid = len(violations) == 0

    # Validate generated Opentrons Python script syntax and entry point
    try:
        tree = py_ast.parse(ot_script)
        func_names = {n.name for n in tree.body if isinstance(n, py_ast.FunctionDef)}
        if "run" not in func_names:
            violations.append("Opentrons script missing 'def run(protocol):' entrypoint")
        if "apiLevel" not in ot_script:
            violations.append("Opentrons script missing metadata 'apiLevel'")
    except SyntaxError as e:
        violations.append(f"Opentrons script SyntaxError: {e}")

    return len(violations) == 0, json_protocol_valid, violations


def run_lab_backend_and_validate(ast: Any) -> Dict[str, Any]:
    """Generate lab protocol and run independent validator (+ opentrons.simulate if available)."""
    try:
        lab_gen = LabCodeGenerator()
        protocol = lab_gen.generate(ast)
        ot_script = lab_gen.generate_opentrons_script()
    except Exception as e:
        return {
            "protocol_valid": False,
            "json_protocol_valid": False,
            "protocol_violations": [f"LabCodeGeneratorError: {e}"],
            "sim_accepted": None,
            "sim_skipped": True,
        }

    protocol_valid, json_protocol_valid, violations = validate_lab_protocol(protocol, ot_script)

    sim_accepted: Optional[bool] = None
    sim_skipped = True
    try:
        import opentrons.simulate  # type: ignore

        sim_skipped = False
        try:
            opentrons.simulate.simulate(io.StringIO(ot_script))
            sim_accepted = True
        except Exception as e:
            sim_accepted = False
            violations.append(f"OpentronsSimulateError: {e}")
    except ImportError:
        sim_skipped = True
        sim_accepted = None

    return {
        "protocol_valid": protocol_valid,
        "json_protocol_valid": json_protocol_valid,
        "protocol_violations": violations,
        "sim_accepted": sim_accepted,
        "sim_skipped": sim_skipped,
    }


def load_completed_runs(jsonl_path: str, retry_budget: int) -> Tuple[set, List[Dict[str, Any]]]:
    """
    Read existing JSONL for --resume.
    Returns (completed_keys, valid_records_for_completed_runs) so partial interrupted
    runs are cleanly discarded and re-executed without duplicates.
    """
    if not os.path.exists(jsonl_path):
        return set(), []

    grouped: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    with open(jsonl_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            key = (int(rec["prompt_id"]), int(rec["repetition"]))
            grouped.setdefault(key, []).append(rec)

    completed_keys = set()
    kept_records: List[Dict[str, Any]] = []
    for key, recs in grouped.items():
        recs.sort(key=lambda r: int(r["attempt_index"]))
        last = recs[-1]
        is_complete = bool(last.get("compiler_accepted")) or int(last.get("attempt_index", -1)) >= retry_budget
        if is_complete:
            completed_keys.add(key)
            kept_records.extend(recs)

    return completed_keys, kept_records


def build_repair_prompt_for_mode(
    mode: str,
    engine_helper: AutoRepairEngine,
    request: str,
    candidate_code: str,
    val_result: ValidationResult,
) -> str:
    if mode == "with_diagnostics":
        return engine_helper.build_repair_prompt(request, candidate_code, val_result)
    if mode == "no_diagnostics":
        return NO_DIAGNOSTICS_PROMPT_TEMPLATE.format(
            request=request,
            candidate_code=candidate_code,
        )
    raise ValueError(f"Unsupported mode: {mode}")


def create_client(provider: str, model: str, temperature: float, max_tokens: int) -> BaseLLMClient:
    if provider == "gemini":
        return InstrumentedGeminiClient(model=model, temperature=temperature, max_tokens=max_tokens)
    if provider == "openai":
        return InstrumentedOpenAIClient(model=model, temperature=temperature, max_tokens=max_tokens)
    if provider == "mock":
        return BenchmarkMockClient(model=model)
    raise ValueError(f"Unsupported provider: {provider}")


def resolve_path(path_arg: str, initial_cwd: str) -> str:
    if os.path.isabs(path_arg):
        return path_arg
    from_cwd = os.path.abspath(os.path.join(initial_cwd, path_arg))
    if os.path.exists(from_cwd):
        return from_cwd
    return os.path.abspath(os.path.join(BIOSCRIPT_DIR, path_arg))


def main() -> None:
    initial_cwd = os.getcwd()
    parser_cli = argparse.ArgumentParser(description="BioScript Evaluation Runner v2")
    parser_cli.add_argument("--provider", choices=["gemini", "openai", "mock"], default="mock")
    parser_cli.add_argument("--model", default=None, help="Model ID (defaults per provider)")
    parser_cli.add_argument("--mode", choices=["with_diagnostics", "no_diagnostics"], required=True)
    parser_cli.add_argument("--repeats", type=int, default=3)
    parser_cli.add_argument("--retry-budget", type=int, default=3)
    parser_cli.add_argument("--temperature", type=float, default=0.0)
    parser_cli.add_argument("--max-tokens", type=int, default=512)
    parser_cli.add_argument("--prompts", default=os.path.join("results", "revision_v2", "prompts_60_clean.json"))
    parser_cli.add_argument("--out-dir", default=os.path.join("results", "revision_v2"))
    parser_cli.add_argument("--resume", action="store_true")
    args = parser_cli.parse_args()

    default_models = {
        "gemini": "gemini-3.5-flash-lite",
        "openai": "gpt-4o-mini",
        "mock": "mock-bioscript-v2",
    }
    model_id = args.model or default_models[args.provider]

    prompts_path = resolve_path(args.prompts, initial_cwd)
    out_dir = os.path.abspath(os.path.join(BIOSCRIPT_DIR, args.out_dir)) if not os.path.isabs(args.out_dir) else args.out_dir
    if os.path.exists(os.path.dirname(os.path.abspath(os.path.join(initial_cwd, args.out_dir)))) and not os.path.isabs(args.out_dir):
        # Prefer BIOSCRIPT_DIR-relative when invoked from repo or BioScript root
        out_dir = os.path.abspath(os.path.join(BIOSCRIPT_DIR, args.out_dir))
    os.makedirs(out_dir, exist_ok=True)

    with open(prompts_path, "r", encoding="utf-8") as f:
        prompts = json.load(f)

    out_jsonl = os.path.join(
        out_dir,
        f"attempts_{_safe_slug(args.provider)}_{_safe_slug(model_id)}_{args.mode}.jsonl",
    )

    completed_keys = set()
    if args.resume and os.path.exists(out_jsonl):
        completed_keys, kept_records = load_completed_runs(out_jsonl, args.retry_budget)
        with open(out_jsonl, "w", encoding="utf-8") as f:
            for rec in kept_records:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"[RESUME] Preserved {len(completed_keys)} completed runs ({len(kept_records)} attempts).")
    elif os.path.exists(out_jsonl) and not args.resume:
        # Start fresh for this specific output file when --resume is not passed
        with open(out_jsonl, "w", encoding="utf-8") as f:
            pass

    client = create_client(args.provider, model_id, args.temperature, args.max_tokens)
    validator = CompilerValidator()
    engine_helper = AutoRepairEngine(validator=validator, client=client, max_retries=args.retry_budget + 1, verbose=False)
    system_prompt = BIOSCRIPT_SPECIFICATION

    # Ensure relative FASTA paths (e.g., examples/gene.fasta) resolve during CompilerValidator.validate
    os.chdir(BIOSCRIPT_DIR)

    total_runs = len(prompts) * args.repeats
    done_runs = 0
    accepted_runs = 0

    print(
        f"Starting BioScript Eval v2 | provider={args.provider} model={model_id} "
        f"mode={args.mode} prompts={len(prompts)} repeats={args.repeats} retry_budget={args.retry_budget}"
    )

    with open(out_jsonl, "a", encoding="utf-8") as log_f:
        for p in prompts:
            prompt_id = int(p["prompt_id"])
            request_text = p["request"]
            fault_category = p["fault_category"]
            expected_compilable = bool(p["expected_compilable"])

            for rep in range(1, args.repeats + 1):
                if (prompt_id, rep) in completed_keys:
                    done_runs += 1
                    continue

                current_prompt = engine_helper.build_initial_prompt(request_text)
                run_accepted = False

                for k in range(0, args.retry_budget + 1):
                    ts = _utc_now_iso()
                    if isinstance(client, BenchmarkMockClient):
                        resp = client.generate_with_meta(
                            current_prompt,
                            system_prompt=system_prompt,
                            context={
                                "prompt_id": prompt_id,
                                "fault_category": fault_category,
                                "mode": args.mode,
                                "attempt_index": k,
                                "repetition": rep,
                            },
                        )
                    else:
                        resp = client.generate_with_meta(current_prompt, system_prompt=system_prompt)

                    extracted_code = AutoRepairEngine.extract_code(resp.raw_text)

                    t_c0 = time.perf_counter()
                    val_result = validator.validate(extracted_code)
                    compile_time_ms = (time.perf_counter() - t_c0) * 1000.0

                    py_meta = {
                        "py_exec_success": None,
                        "py_warnings": [],
                        "py_error": None,
                        "py_output": None,
                    }
                    lab_meta = {
                        "protocol_valid": None,
                        "json_protocol_valid": None,
                        "protocol_violations": [],
                        "sim_accepted": None,
                        "sim_skipped": True,
                    }

                    if val_result.is_valid:
                        py_meta = run_python_backend(val_result.ast)
                        lab_meta = run_lab_backend_and_validate(val_result.ast)

                    record = {
                        "prompt_id": prompt_id,
                        "fault_category": fault_category,
                        "expected_compilable": expected_compilable,
                        "repetition": rep,
                        "attempt_index": k,
                        "attempt_number": k + 1,
                        "mode": args.mode,
                        "provider": args.provider,
                        "model_requested": model_id,
                        "model_version_returned": resp.model_version_returned,
                        "api_response_headers": resp.api_response_headers,
                        "timestamp_utc": ts,
                        "system_prompt": system_prompt,
                        "full_prompt_sent": current_prompt,
                        "raw_provider_response": resp.raw_text,
                        "extracted_code": extracted_code,
                        "api_latency_ms": resp.api_latency_ms,
                        "compile_time_ms": round(compile_time_ms, 3),
                        "compiler_accepted": val_result.is_valid,
                        "failing_stage": val_result.stage,
                        "error_class": val_result.error_type,
                        "compiler_message": val_result.error_message,
                        "api_error": resp.api_error,
                        **py_meta,
                        **lab_meta,
                    }
                    log_f.write(json.dumps(record, ensure_ascii=False) + "\n")
                    log_f.flush()

                    if val_result.is_valid:
                        run_accepted = True
                        accepted_runs += 1
                        break

                    if k < args.retry_budget:
                        current_prompt = build_repair_prompt_for_mode(
                            args.mode,
                            engine_helper,
                            request_text,
                            extracted_code,
                            val_result,
                        )

                done_runs += 1

    print(
        f"Completed {done_runs}/{total_runs} runs "
        f"(newly accepted in this invocation: {accepted_runs}). Log: {out_jsonl}"
    )


if __name__ == "__main__":
    main()
