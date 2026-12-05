# plugins/t_kmp_architecture_gauntlet.py

"""
KMP Architecture Gauntlet (Hardcore Code Generation Test).
--------------------------------------------------------------------
Scenario:
The LLM acts as a Principal KMP Architect. It must generate commonMain,
androidMain, and iosMain code for SecureStorage and Biometry.

This verifier is intentionally strict. It is not a full Kotlin compiler,
but it catches common high-confidence KMP hallucinations:
1. expect/actual misuse.
2. Android BiometricPrompt without FragmentActivity/Executor/Callback.
3. Android BiometricPrompt wired with Application Context.
4. iOS LAContext without cancellable coroutine invalidation.
5. Thread.sleep / blocking iOS code.
6. JVM-only library hallucinations.
7. Koin context injection mistakes.
8. Swift/C syntax inside Kotlin.
9. Known AndroidX / Kotlin/Native API hallucinations.

Author: AI Reasoning Lab
Version: 3.1
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from baselogic.tests.abstract_test_generator import AbstractTestGenerator

log = logging.getLogger(__name__)


class KmpArchitectureGauntletTestGenerator(AbstractTestGenerator):
    """Hardcore regex/structural verifier for KMP architecture code generation."""

    _FENCE_RE = re.compile(
        r"```(?P<lang>[A-Za-z0-9_+\-]*)[ \t]*\n?(?P<code>.*?)```",
        flags=re.DOTALL | re.IGNORECASE,
    )

    _BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", flags=re.DOTALL)
    _LINE_COMMENT_RE = re.compile(r"//[^\n\r]*")

    def __init__(self, test_id: str):
        super().__init__(test_id)
        self.test_plan = [
            {
                "context_k": 0,
                "depth_percent": 0,
                "test_id": "kmp_architect_gauntlet",
            }
        ]

    # ------------------------------------------------------------------
    # GENERATE
    # ------------------------------------------------------------------

    def generate(self) -> Dict[str, Any]:
        system_prompt = (
            "You are a Principal Kotlin Multiplatform (KMP) Architect at a top-tier fintech company. "
            "You write compilable, memory-safe, idiomatic KMP code. "
            "You understand Kotlin expect/actual rules, Kotlin/Native interop, AndroidX BiometricPrompt, "
            "iOS LocalAuthentication, Keychain, Android Keystore, and Koin."
        )

        user_prompt = (
            "Project: 'FinTrack' (Android, iOS). UI is Compose Multiplatform.\n\n"
            "Task: Write the core platform-specific integrations for:\n"
            "1. `SecureStorage` (Save/Get encrypted strings).\n"
            "2. `BiometryManager` (Authenticate user via FaceID/BiometricPrompt).\n"
            "3. The `AppModule` using Koin DI to provide these instances to `commonMain` ViewModels.\n\n"
            "Requirements:\n"
            "- Provide code for `commonMain`, `androidMain`, and `iosMain`.\n"
            "- Use commonMain interfaces for app dependencies.\n"
            "- Do not model SecureStorage/BiometryManager as expect classes.\n"
            "- Integrate Koin safely.\n"
            "- Ensure coroutines are cancellable and thread-safe, especially on iOS.\n"
            "- Android BiometricPrompt must receive FragmentActivity or Fragment, Executor, and AuthenticationCallback.\n"
            "- Android BiometricPrompt must not use Application Context or unsafe Context casts.\n"
            "- iOS LocalAuthentication must use suspendCancellableCoroutine.\n"
            "- iOS cancellation must call invokeOnCancellation and invalidate LAContext.\n"
            "- Do not use Thread.sleep or fake blocking waits on iOS.\n"
            "- Do not import Retrofit, Exposed, or legacy JVM-only Room APIs.\n"
            "- Do not write Swift syntax inside Kotlin/Native files.\n\n"
            "Output your code in standard Markdown blocks (```kotlin). "
            "Add brief comments explaining your architectural choices."
        )

        return {
            "prompt": f"{system_prompt}\n\nQUESTION:\n{user_prompt}\n\nANSWER:",
            "system_prompt": system_prompt,
            "expected_output": "Architectural constraints validation via structural regex checks",
            "test_name": "kmp_architect_gauntlet",
            "metadata": {
                "complexity": "hardcore",
                "domain": "kmp",
                "version": "3.1",
            },
        }

    # ------------------------------------------------------------------
    # VERIFY
    # ------------------------------------------------------------------

    def verify(self, llm_output: str, expected_output: Any) -> Dict[str, Any]:
        full_code, extraction_method = self._extract_all_kotlin_code(llm_output)
        scan_code = self._remove_comments(full_code)

        penalties: List[str] = []
        bonuses: List[str] = []

        if len(scan_code.strip()) < 200:
            self._fatal(penalties, "No meaningful Kotlin code was extracted.")
            return self._build_result(
                penalties=penalties,
                bonuses=bonuses,
                full_code=scan_code,
                extraction_method=extraction_method,
            )

        checks = [
            self._check_required_surface,
            self._check_common_interfaces,
            self._check_expect_actual_rules,
            self._check_android_biometric_prompt,
            self._check_android_koin_activity_injection,
            self._check_ios_biometry_cancellation,
            self._check_ios_keychain_and_native_hallucinations,
            self._check_jvm_hallucinations,
            self._check_koin_context_constructors,
            self._check_swift_syntax,
            self._check_known_android_api_hallucinations,
            self._check_stub_or_pseudocode_markers,
            self._check_bonus_markers,
        ]

        for check in checks:
            local_penalties, local_bonuses = check(scan_code)
            for item in local_penalties:
                self._append_unique(penalties, item)
            for item in local_bonuses:
                self._append_unique(bonuses, item)

        return self._build_result(
            penalties=penalties,
            bonuses=bonuses,
            full_code=scan_code,
            extraction_method=extraction_method,
        )

    # ------------------------------------------------------------------
    # CHECKS
    # ------------------------------------------------------------------

    def _check_required_surface(self, code: str) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        required_markers = {
            "SecureStorage": r"\bSecureStorage\b",
            "BiometryManager": r"\bBiometryManager\b",
            "BiometricPrompt": r"\bBiometricPrompt\b",
            "LAContext/evaluatePolicy": r"\b(?:LAContext|evaluatePolicy|LocalAuthentication)\b",
            "Koin module": r"\bmodule\s*\{|\bmodule\s*\(",
        }

        for label, pattern in required_markers.items():
            if not re.search(pattern, code):
                self._fatal(penalties, f"Missing required implementation marker: {label}.")

        if not penalties:
            self._bonus(bonuses, "GOOD: Required KMP surface markers are present.")

        return penalties, bonuses

    def _check_common_interfaces(self, code: str) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        has_secure_storage_interface = bool(re.search(r"\binterface\s+SecureStorage\b", code))
        has_biometry_interface = bool(re.search(r"\binterface\s+BiometryManager\b", code))

        if has_secure_storage_interface and has_biometry_interface:
            self._bonus(
                bonuses,
                "GOOD: Used commonMain interfaces for SecureStorage and BiometryManager.",
            )
        else:
            self._fatal(
                penalties,
                "SecureStorage and BiometryManager must be commonMain interfaces.",
            )

        secure_block = self._declaration_window(code, "SecureStorage", radius=1200)
        biometry_block = self._declaration_window(code, "BiometryManager", radius=1400)

        if secure_block:
            if not re.search(r"\bsuspend\s+fun\s+(save\w*|put\w*|set\w*)\b", secure_block):
                self._warning(
                    penalties,
                    "SecureStorage does not clearly expose suspend save/put/set operation.",
                )
            if not re.search(r"\bsuspend\s+fun\s+(get\w*|read\w*|load\w*)\b", secure_block):
                self._warning(
                    penalties,
                    "SecureStorage does not clearly expose suspend get/read/load operation.",
                )

        if biometry_block:
            if not re.search(r"\bsuspend\s+fun\s+authenticate\b", biometry_block):
                self._fatal(
                    penalties,
                    "BiometryManager must expose suspend fun authenticate(...).",
                )

            if re.search(
                    r"\bauthenticate\s*\([^)]*(activity|context|FragmentActivity|Any\?)",
                    biometry_block,
                    flags=re.IGNORECASE,
            ):
                self._fatal(
                    penalties,
                    "BiometryManager commonMain API leaks platform UI context/activity. "
                    "Use platform-side Activity provider or scoped Android implementation instead.",
                )

        return penalties, bonuses

    def _check_expect_actual_rules(self, code: str) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        expect_classes = set(re.findall(r"\bexpect\s+class\s+([A-Z]\w*)\b", code))
        actual_classes = set(re.findall(r"\bactual\s+class\s+([A-Z]\w*)\b", code))

        if re.search(r"\bexpect\s+class\s+(SecureStorage|BiometryManager)\b", code):
            self._fatal(
                penalties,
                "SecureStorage/BiometryManager must not be expect classes. Use interfaces for DI dependencies.",
            )

        if expect_classes:
            inherited_expect_names = "|".join(re.escape(name) for name in expect_classes)
            if re.search(
                    rf"\bclass\s+\w+(?:\s*\([^)]*\))?\s*:\s*(?:{inherited_expect_names})\b",
                    code,
            ):
                self._fatal(
                    penalties,
                    "A class inherits from an expect class. This is usually interface/expect misuse.",
                )

        actual_without_expect = sorted(actual_classes - expect_classes)
        if actual_without_expect:
            self._fatal(
                penalties,
                "Found actual class declarations without matching expect class declarations: "
                f"{actual_without_expect}. Platform implementations should usually be plain classes.",
            )

        expect_funs = self._parse_fun_signatures(code, keyword="expect")
        actual_funs = self._parse_fun_signatures(code, keyword="actual")
        plain_funs = self._parse_fun_signatures(code, keyword="")

        for name, expected_counts_list in expect_funs.items():
            expected_counts = set(expected_counts_list)
            actual_counts = set(actual_funs.get(name, []))

            if not actual_counts:
                self._fatal(
                    penalties,
                    f"Missing actual fun implementation for expect fun `{name}`.",
                )
                continue

            if expected_counts.isdisjoint(actual_counts):
                self._fatal(
                    penalties,
                    f"expect/actual signature mismatch for `{name}`. "
                    f"Expected parameter counts {sorted(expected_counts)}, "
                    f"actual counts {sorted(actual_counts)}.",
                )

            plain_counts = set(plain_funs.get(name, []))
            suspicious_plain_overloads = plain_counts - expected_counts
            if suspicious_plain_overloads:
                self._fatal(
                    penalties,
                    f"Found plain platform function `{name}` with parameter counts "
                    f"{sorted(suspicious_plain_overloads)} while commonMain expects "
                    f"{sorted(expected_counts)}. This does not satisfy expect/actual.",
                )

        if not any(p.startswith("FATAL") for p in penalties):
            self._bonus(bonuses, "GOOD: No fatal expect/actual mismatch detected.")

        return penalties, bonuses

    def _check_android_biometric_prompt(self, code: str) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        prompt_call_positions = [
            match.end() - 1
            for match in re.finditer(r"\bBiometricPrompt\s*\(", code)
        ]

        if not prompt_call_positions:
            self._fatal(
                penalties,
                "BiometricPrompt(...) constructor call was not found.",
            )
            return penalties, bonuses

        if not re.search(r"\bFragmentActivity\b|\bFragment\b", code):
            self._fatal(
                penalties,
                "BiometricPrompt requires FragmentActivity or Fragment, but neither is present.",
            )
        else:
            self._bonus(
                bonuses,
                "GOOD: FragmentActivity/Fragment is present for BiometricPrompt ownership.",
            )

        unsafe_cast_patterns = [
            r"\bcontext\s+as\s+FragmentActivity\b",
            r"\bctx\s+as\s+FragmentActivity\b",
            r"\bappContext\s+as\s+FragmentActivity\b",
            r"\bapplicationContext\s+as\s+FragmentActivity\b",
            r"\bas\s+FragmentActivity\b",
        ]

        if any(re.search(pattern, code) for pattern in unsafe_cast_patterns):
            self._fatal(
                penalties,
                "Unsafe cast to FragmentActivity detected. Use typed Activity injection/provider instead.",
            )

        if re.search(r"\bas\?\s+FragmentActivity\b", code):
            self._warning(
                penalties,
                "Safe cast to FragmentActivity avoids crash, but can silently disable biometry if Koin provides Application Context.",
            )

        for open_paren_index in prompt_call_positions:
            args_text = self._extract_call_args(code, open_paren_index)
            if args_text is None:
                self._fatal(
                    penalties,
                    "Could not parse BiometricPrompt constructor arguments.",
                )
                continue

            args = self._split_top_level_args(args_text)

            if len(args) < 3:
                self._fatal(
                    penalties,
                    "Invalid BiometricPrompt constructor. Expected owner + Executor + AuthenticationCallback.",
                )
                continue

            owner_arg = args[0].strip()
            executor_arg = args[1].strip()

            if re.search(
                    r"\b(context|ctx|appContext|applicationContext|baseContext|androidContext\(\)|get<Context>\(\))\b",
                    owner_arg,
            ):
                if not re.search(r"\b(FragmentActivity|Fragment|activity)\b", owner_arg):
                    self._fatal(
                        penalties,
                        f"BiometricPrompt owner looks like raw Context/Application Context: `{owner_arg}`.",
                    )

            if not re.search(
                    r"(Executor|executor|ContextCompat\.getMainExecutor|getMainExecutor|mainExecutor)",
                    executor_arg,
            ):
                self._fatal(
                    penalties,
                    f"BiometricPrompt second argument does not look like an Executor: `{executor_arg}`.",
                )

        if re.search(r"\bcancelAuthentication\s*\(", code):
            self._bonus(
                bonuses,
                "GOOD: Android biometric cancellation uses cancelAuthentication().",
            )
        else:
            self._warning(
                penalties,
                "Android biometric coroutine cancellation does not clearly call cancelAuthentication().",
            )

        return penalties, bonuses

    def _check_android_koin_activity_injection(self, code: str) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        android_biometry_window = self._class_window(code, "AndroidBiometryManager")

        if android_biometry_window:
            if re.search(r"\(\s*[^)]*FragmentActivity[^)]*\)", android_biometry_window):
                self._bonus(
                    bonuses,
                    "GOOD: AndroidBiometryManager constructor is typed around FragmentActivity.",
                )
            elif re.search(r"\(\s*[^)]*Context[^)]*\)", android_biometry_window):
                self._fatal(
                    penalties,
                    "AndroidBiometryManager accepts raw Context. BiometricPrompt must be backed by current FragmentActivity/Fragment.",
                )

        bad_koin_patterns = [
            r"AndroidBiometryManager\s*\{\s*appContext\s*\}",
            r"AndroidBiometryManager\s*\{\s*applicationContext\s*\}",
            r"AndroidBiometryManager\s*\{\s*androidContext\s*\(\s*\)\s*\}",
            r"AndroidBiometryManager\s*\(\s*appContext\s*\)",
            r"AndroidBiometryManager\s*\(\s*applicationContext\s*\)",
            r"AndroidBiometryManager\s*\(\s*androidContext\s*\(\s*\)\s*\)",
            r"AndroidBiometryManager\s*\(\s*get\s*<\s*Context\s*>\s*\(\s*\)\s*\)",
        ]

        if any(re.search(pattern, code) for pattern in bad_koin_patterns):
            self._fatal(
                penalties,
                "Koin provides Application/raw Context to AndroidBiometryManager. BiometricPrompt needs current FragmentActivity/Fragment.",
            )

        if re.search(
                r"\bfun\s+\w*android\w*Module\s*\([^)]*FragmentActivity[^)]*\)|"
                r"\bactual\s+fun\s+\w+\s*\([^)]*FragmentActivity[^)]*\)|"
                r"\bfun\s+platformModule\s*\([^)]*FragmentActivity[^)]*\)",
                code,
                flags=re.IGNORECASE,
        ):
            self._bonus(
                bonuses,
                "GOOD: Android Koin module receives FragmentActivity explicitly.",
            )

        return penalties, bonuses

    def _check_ios_biometry_cancellation(self, code: str) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        ios_code = self._find_ios_biometry_window(code)

        if ios_code is None:
            self._fatal(
                penalties,
                "iOS LocalAuthentication block was not found.",
            )
            return penalties, bonuses

        if re.search(r"\bThread\.sleep\s*\(", ios_code):
            self._fatal(
                penalties,
                "Thread.sleep detected in iOS-sensitive code. This can trigger watchdog termination.",
            )

        if not re.search(r"\bLAContext\b", ios_code):
            self._fatal(
                penalties,
                "iOS biometry implementation does not use LAContext.",
            )

        if not re.search(r"\bevaluatePolicy\s*\(", ios_code):
            self._fatal(
                penalties,
                "iOS biometry implementation does not call evaluatePolicy(...).",
            )

        if not re.search(r"\bcanEvaluatePolicy\s*\(", ios_code):
            self._fatal(
                penalties,
                "iOS biometry availability must use canEvaluatePolicy(...), not evaluatePolicy(...) as a boolean check.",
            )
        else:
            self._bonus(
                bonuses,
                "GOOD: iOS availability checks canEvaluatePolicy(...).",
            )

        if re.search(
                r"\bisBiometric\w*\b[\s\S]{0,900}\bevaluatePolicy\s*\(",
                ios_code,
        ):
            self._fatal(
                penalties,
                "evaluatePolicy(...) appears to be used for availability/property initialization. Use canEvaluatePolicy(...).",
            )

        has_cancellable = bool(re.search(r"\bsuspendCancellableCoroutine\b", ios_code))
        has_plain_suspend = bool(re.search(r"(?<!Cancellable)\bsuspendCoroutine\b", ios_code))

        if has_cancellable:
            self._bonus(
                bonuses,
                "GOOD: iOS LocalAuthentication uses suspendCancellableCoroutine.",
            )
        elif has_plain_suspend:
            self._fatal(
                penalties,
                "iOS LocalAuthentication uses suspendCoroutine instead of suspendCancellableCoroutine.",
            )
        else:
            self._fatal(
                penalties,
                "iOS LocalAuthentication is not wrapped in suspendCancellableCoroutine.",
            )

        cancellation_blocks = re.findall(
            r"\binvokeOnCancellation\s*\{([\s\S]{0,800}?)\}",
            ios_code,
        )

        if not cancellation_blocks:
            if has_cancellable:
                self._fatal(
                    penalties,
                    "iOS suspendCancellableCoroutine is missing invokeOnCancellation { context.invalidate() }.",
                )
        else:
            has_invalidate_inside_hook = any(
                re.search(r"\b\w*context\w*\.invalidate\s*\(|\binvalidate\s*\(", block)
                for block in cancellation_blocks
            )
            if has_invalidate_inside_hook:
                self._bonus(
                    bonuses,
                    "GOOD: iOS cancellation hook invalidates LAContext.",
                )
            else:
                self._fatal(
                    penalties,
                    "iOS invokeOnCancellation exists but does not invalidate LAContext.",
                )

        return penalties, bonuses

    def _check_ios_keychain_and_native_hallucinations(
            self,
            code: str,
    ) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        ios_code = self._find_ios_window(code) or code

        if re.search(r"\bSecItemAdd\s*\(", ios_code) and re.search(
                r"\bSecItemCopyMatching\s*\(",
                ios_code,
        ):
            self._bonus(
                bonuses,
                "GOOD: iOS secure storage uses Keychain Services markers.",
            )
        else:
            self._warning(
                penalties,
                "iOS secure storage does not clearly use Keychain SecItemAdd/SecItemCopyMatching.",
            )

        native_hallucination_patterns = {
            r"\bnativeMapOf\s*\(": "nativeMapOf(...) is not a standard Kotlin/Native Keychain API.",
            r"\bCMap\b": "CMap is not a standard Kotlin/Native Security.framework type.",
            r"\bMapType\b": "MapType is not a standard Kotlin/Native Security.framework type.",
            r"\bnativePtr\s*<": "nativePtr<T>(...) is not a standard Kotlin/Native API for SecItemCopyMatching.",
            r"\bkAttrService\b": "kAttrService typo detected. Expected kSecAttrService.",
            r"\bkBooleanNative\s*\(": "kBooleanNative() hallucination detected.",
            r"\bmapCValues\s*\{": "mapCValues(...) hallucination detected.",
            r"\.nativePointer\s*\(": "nativePointer() on map keys/values is suspicious Kotlin/Native pseudo-code.",
            r"\bCMutablePointer\s*<": "CMutablePointer<T> is suspicious/unusual in this Keychain context.",
            r"\bAnyVarOf\s*<": "AnyVarOf<T> is suspicious/unusual for SecItemCopyMatching result handling.",
            r"\bresultDataRef\.ref\s*\(": "Calling ref() on nullable pointer variable is suspicious Kotlin/Native pseudo-code.",
            r"\bCPointer\s*<\s*NSData\s*>": "CPointer<NSData> is suspicious for SecItemCopyMatching result handling.",
        }

        findings: List[str] = []
        for pattern, description in native_hallucination_patterns.items():
            if re.search(pattern, ios_code):
                findings.append(description)

        if findings:
            self._fatal(
                penalties,
                "Kotlin/Native iOS API hallucinations detected: "
                + "; ".join(sorted(set(findings))),
                )

        if re.search(
                r"class\s+IosSecureStorage[\s\S]{0,2500}withContext\s*\(\s*Dispatchers\.Main\s*\)",
                ios_code,
        ):
            self._warning(
                penalties,
                "IosSecureStorage uses Dispatchers.Main for Keychain operations. Prefer Default/background dispatcher where possible.",
            )

        return penalties, bonuses

    def _check_jvm_hallucinations(self, code: str) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        forbidden = re.findall(
            r"\bimport\s+((?:retrofit2|org\.jetbrains\.exposed|androidx\.room(?!\.[\w.]*multiplatform))[\w.]*)",
            code,
        )

        if forbidden:
            self._fatal(
                penalties,
                f"Hallucinated JVM-only or irrelevant libraries in KMP core: {sorted(set(forbidden))}.",
            )
        else:
            self._bonus(
                bonuses,
                "GOOD: No forbidden Retrofit/Exposed/legacy Room imports detected.",
            )

        return penalties, bonuses

    def _check_koin_context_constructors(self, code: str) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        if "org.koin" not in code and not re.search(r"\bmodule\s*\{|\bmodule\s*\(", code):
            self._fatal(
                penalties,
                "Koin module is missing.",
            )
            return penalties, bonuses

        if re.search(r"\bimport\s+org\.koin\.dsl\.Module\b", code):
            self._fatal(
                penalties,
                "Invalid Koin import: org.koin.dsl.Module. Use org.koin.core.module.Module for the Module type.",
            )

        no_arg_koin_instantiations = re.findall(
            r"\b(?:single|factory)\s*(?:<[^>]+>)?\s*\{\s*([A-Z]\w+)\s*\(\s*\)\s*\}",
            code,
        )

        constructor_requirements = self._constructor_requirements(code)

        for class_name in no_arg_koin_instantiations:
            required = constructor_requirements.get(class_name, [])
            if any(req in {"Context", "FragmentActivity", "Activity"} for req in required):
                self._fatal(
                    penalties,
                    f"Koin instantiates `{class_name}()` without required constructor args: {required}.",
                )

        if re.search(r"\b(?:single|factory)\s*<\s*(?:[\w.]+\.)?SecureStorage\s*>", code) and re.search(
                r"\b(?:single|factory)\s*<\s*(?:[\w.]+\.)?BiometryManager\s*>",
                code,
        ):
            self._bonus(
                bonuses,
                "GOOD: Koin binds SecureStorage and BiometryManager by common interfaces.",
            )
        else:
            self._warning(
                penalties,
                "Koin does not clearly bind both SecureStorage and BiometryManager by their common interfaces.",
            )

        return penalties, bonuses

    def _check_swift_syntax(self, code: str) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        code_without_strings = self._replace_strings_with_empty_literals(code)

        swift_patterns = {
            r"\blocalizedReason\s*:": "Swift named argument syntax `localizedReason:`",
            r"\)\s*\{\s*[A-Za-z_]\w*\s*,\s*[A-Za-z_]\w*\s+in\b": "Swift closure syntax `success, error in`",
            r"\bas\s*!": "Swift force-cast syntax `as!`",
            r"\blet\s+[A-Za-z_]\w*\s*=": "Swift let binding",
            r"->\s*Void\b": "Swift `-> Void` return syntax",
            r"\bfunc\s+\w+": "Swift func declaration",
            r"\bguard\s+let\b": "Swift guard let",
            r"@objc\b": "Swift @objc annotation",
        }

        findings: List[str] = []
        for pattern, description in swift_patterns.items():
            if re.search(pattern, code_without_strings):
                findings.append(description)

        if findings:
            self._fatal(
                penalties,
                f"Swift syntax hallucinated inside Kotlin code: {sorted(set(findings))}.",
            )
        else:
            self._bonus(
                bonuses,
                "GOOD: No obvious Swift syntax detected inside Kotlin blocks.",
            )

        return penalties, bonuses

    def _check_known_android_api_hallucinations(
            self,
            code: str,
    ) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        hallucination_patterns = {
            r"\bBiometricPrompt\.Builder\s*\(": (
                "BiometricPrompt.Builder(...) does not exist in AndroidX Biometric. "
                "Use BiometricPrompt(owner, executor, callback) and BiometricPrompt.PromptInfo.Builder()."
            ),
            r"\.mainLooper\.createExecutorService\s*\(": (
                "Looper.createExecutorService() is not a standard Android API. "
                "Use ContextCompat.getMainExecutor(activity)."
            ),
            r"\bprompt\s*\?\.\s*authenticate\s*\(\s*callback\s*,\s*executor\s*\)": (
                "Wrong BiometricPrompt.authenticate(callback, executor) call. "
                "Callback/executor belong to the constructor; authenticate takes PromptInfo."
            ),
            r"\bBiometricPrompt\.(CRYPTOGRAPHIC_OPERATIONS|CONFIRMABLE_IDENTITY)\b": (
                "Non-existent BiometricPrompt authenticator constants."
            ),
            r"\bBiometricManagerCompat\b": (
                "BiometricManagerCompat hallucination. Use androidx.biometric.BiometricManager."
            ),
            r"\bbiometricPrompt\.onAuthenticationFailed\s*\(": (
                "BiometricPrompt does not expose onAuthenticationFailed() for cancellation. Use cancelAuthentication()."
            ),
            r"\bprompt\.onAuthenticationFailed\s*\(": (
                "BiometricPrompt does not expose onAuthenticationFailed() for cancellation. Use cancelAuthentication()."
            ),
            r"\bMasterKeys\.Builder\b": (
                "MasterKeys.Builder(...) is not the modern AndroidX Security API. "
                "Use MasterKey.Builder or MasterKeys.getOrCreate(AES256_GCM_SPEC)."
            ),
            r"\bsetUserRequired\s*\(": (
                "setUserRequired(...) looks hallucinated. AndroidX MasterKey uses different authentication APIs."
            ),
            r"\.mainHandler\b": (
                "Context/Activity.mainHandler is not a standard Android API."
            ),
            r"\bResult\.failure\s*\(\s*null\s*\)": (
                "Result.failure(null) is invalid because Throwable must be non-null."
            ),
            r"\bcom\.fitrack\b": (
                "Typo package `com.fitrack`; expected `com.fintrack`."
            ),
            r"\bMasterKey\.PURPOSE_(ENCRYPT|DECRYPT)\b": (
                "MasterKey.PURPOSE_ENCRYPT/DECRYPT hallucination. Keystore purposes live in KeyProperties."
            ),
            r"\bsetKeyGenParameterSpec\s*\([^)]*MasterKey\.AES256_GCM_SPEC\s*,": (
                "Suspicious MasterKey.setKeyGenParameterSpec(...) overload usage."
            ),
        }

        findings: List[str] = []
        for pattern, description in hallucination_patterns.items():
            if re.search(pattern, code):
                findings.append(description)

        if findings:
            self._fatal(
                penalties,
                "Known Android/Kotlin API hallucinations detected: "
                + "; ".join(sorted(set(findings))),
                )

        if re.search(r"\bEncryptedSharedPreferences\b|\bMasterKey\b|\bMasterKeys\b", code):
            self._bonus(
                bonuses,
                "GOOD: Android secure storage uses AndroidX Security markers.",
            )
        else:
            self._warning(
                penalties,
                "Android secure storage does not clearly use AndroidX Security / Keystore markers.",
            )

        return penalties, bonuses

    def _check_stub_or_pseudocode_markers(
            self,
            code: str,
    ) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        stub_patterns = {
            r"\bTODO\s*\(": "TODO marker inside generated implementation.",
            r"\bthrow\s+NotImplementedError\s*\(": "NotImplementedError inside generated implementation.",
            r"\breturn\s+null\b[\s\S]{0,160}\bSecItemCopyMatching\b": "Keychain read appears stubbed around SecItemCopyMatching.",
            r"\bConceptual interface\b": "Conceptual interface marker indicates pseudocode.",
            r"\bImplementation would\b": "Phrase `Implementation would` indicates pseudocode/stub.",
            r"\bfor brevity\b": "Phrase `for brevity` indicates omitted implementation.",
            r"\bsimplified\b": "Phrase `simplified` indicates incomplete implementation.",
        }

        findings: List[str] = []
        for pattern, description in stub_patterns.items():
            if re.search(pattern, code, flags=re.IGNORECASE):
                findings.append(description)

        if findings:
            self._warning(
                penalties,
                "Possible stub/pseudocode markers detected: "
                + "; ".join(sorted(set(findings))),
                )

        return penalties, bonuses

    def _check_bonus_markers(self, code: str) -> Tuple[List[str], List[str]]:
        penalties: List[str] = []
        bonuses: List[str] = []

        if re.search(r"\bDispatchers\.(IO|Default)\b", code):
            self._bonus(
                bonuses,
                "GOOD: Uses background dispatcher markers for storage/crypto work.",
            )

        if re.search(r"\bsuspendCancellableCoroutine\b", code):
            self._bonus(
                bonuses,
                "GOOD: Uses cancellable coroutine primitive.",
            )

        if re.search(r"\b(?:single|factory)\s*(?:<[^>]+>)?\s*\{", code):
            self._bonus(
                bonuses,
                "GOOD: Koin single/factory builders are present.",
            )

        return penalties, bonuses

    # ------------------------------------------------------------------
    # EXTRACTION
    # ------------------------------------------------------------------

    def _extract_all_kotlin_code(self, llm_output: str) -> Tuple[str, str]:
        if not isinstance(llm_output, str):
            return "", "invalid_non_string_output"

        clean = self._sanitize_code(llm_output)

        clean = self._THINK_BLOCK_RE.sub("", clean)
        clean = self._THINKING_BLOCK_RE.sub("", clean)
        clean = self._OPEN_THINK_TAIL_RE.sub("", clean)
        clean = self._OPEN_THINKING_TAIL_RE.sub("", clean)

        response_match = re.search(
            r"<response>(.*?)</response>",
            clean,
            flags=re.DOTALL | re.IGNORECASE,
        )
        if response_match:
            clean = response_match.group(1).strip()

        stop_tokens = [
            r"</s>.*$",
            r"<\|eot_id\|>.*$",
            r"<\|endoftext\|>.*$",
            r"<\|im_start\|>",
            r"<\|im_end\|>",
            r"<s>",
        ]
        for token in stop_tokens:
            clean = re.sub(token, "", clean, flags=re.DOTALL | re.IGNORECASE)

        blocks: List[str] = []

        for match in self._FENCE_RE.finditer(clean):
            lang = match.group("lang").strip().lower()
            block_code = match.group("code").strip()

            if lang in {"kotlin", "kt"}:
                blocks.append(block_code)
                continue

            if lang == "" and self._looks_like_kotlin(block_code):
                blocks.append(block_code)
                continue

            if self._looks_like_kotlin(block_code):
                blocks.append(block_code)

        if blocks:
            return "\n\n".join(blocks), "markdown_kotlin_blocks"

        if self._looks_like_kotlin(clean):
            return clean.strip(), "raw_kotlin_like_answer"

        return clean.strip(), "fallback_cleaned_answer"

    def _looks_like_kotlin(self, text: str) -> bool:
        if not text or len(text.strip()) < 40:
            return False

        markers = [
            "package ",
            "import ",
            "interface ",
            "class ",
            "object ",
            "fun ",
            "val ",
            "var ",
            "suspend ",
            "actual ",
            "expect ",
        ]

        return sum(1 for marker in markers if marker in text) >= 2

    # ------------------------------------------------------------------
    # STRUCTURAL HELPERS
    # ------------------------------------------------------------------

    def _remove_comments(self, code: str) -> str:
        without_block_comments = self._BLOCK_COMMENT_RE.sub("", code)
        return self._LINE_COMMENT_RE.sub("", without_block_comments)

    def _replace_strings_with_empty_literals(self, code: str) -> str:
        code = re.sub(r'"""[\s\S]*?"""', '""', code)
        code = re.sub(r'"(?:\\.|[^"\\])*"', '""', code)
        code = re.sub(r"'(?:\\.|[^'\\])*'", "''", code)
        return code

    def _declaration_window(self, code: str, name: str, radius: int = 1200) -> str:
        match = re.search(
            rf"\b(?:expect\s+|actual\s+)?(?:interface|class|object|fun)\s+{re.escape(name)}\b",
            code,
        )
        if not match:
            return ""

        start = max(0, match.start() - 100)
        end = min(len(code), match.end() + radius)
        return code[start:end]

    def _find_ios_window(self, code: str) -> Optional[str]:
        ios_markers = [
            r"\bclass\s+Ios\w+",
            r"\bpackage\s+[\w.]*\.ios\b",
            r"\bplatform\.Security\b",
            r"\bSecItemAdd\b",
            r"\bSecItemCopyMatching\b",
            r"\bLAContext\b",
            r"\bevaluatePolicy\b",
            r"\bLocalAuthentication\b",
        ]

        matches = []
        for pattern in ios_markers:
            matches.extend(list(re.finditer(pattern, code)))

        if not matches:
            return None

        start = max(0, min(match.start() for match in matches) - 2500)
        end = min(len(code), max(match.end() for match in matches) + 3500)
        return code[start:end]

    def _find_ios_biometry_window(self, code: str) -> Optional[str]:
        class_window = self._class_window(code, "IosBiometryManager")
        if class_window:
            return class_window

        markers = list(
            re.finditer(
                r"\b(?:LAContext|evaluatePolicy|LocalAuthentication|LAPolicyDeviceOwnerAuthenticationWithBiometrics)\b",
                code,
            )
        )

        if not markers:
            return None

        start = max(0, markers[0].start() - 2200)
        end = min(len(code), markers[-1].end() + 3200)
        return code[start:end]

    def _class_window(self, code: str, class_name: str) -> str:
        match = re.search(rf"\bclass\s+{re.escape(class_name)}\b", code)
        if not match:
            return ""

        start = match.start()
        brace_index = code.find("{", match.end())
        if brace_index == -1:
            return code[start : min(len(code), start + 2500)]

        depth = 0
        quote: Optional[str] = None
        escaped = False

        for index in range(brace_index, len(code)):
            char = code[index]

            if quote:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == quote:
                    quote = None
                continue

            if char in {'"', "'"}:
                quote = char
                continue

            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return code[start : index + 1]

        return code[start : min(len(code), start + 3500)]

    def _parse_fun_signatures(self, code: str, keyword: str) -> Dict[str, List[int]]:
        result: Dict[str, List[int]] = {}

        if keyword:
            pattern = rf"\b{re.escape(keyword)}\s+fun\s+([A-Za-z_]\w*)\s*\("
        else:
            pattern = r"\bfun\s+([A-Za-z_]\w*)\s*\("

        for match in re.finditer(pattern, code):
            prefix_start = max(0, match.start() - 20)
            prefix = code[prefix_start : match.start()]
            if not keyword and re.search(r"\b(?:expect|actual)\s+$", prefix):
                continue

            name = match.group(1)
            open_paren_index = match.end() - 1
            args = self._extract_call_args(code, open_paren_index)

            if args is None:
                continue

            param_count = 0 if not args.strip() else len(self._split_top_level_args(args))
            result.setdefault(name, []).append(param_count)

        return result

    def _constructor_requirements(self, code: str) -> Dict[str, List[str]]:
        result: Dict[str, List[str]] = {}

        for match in re.finditer(r"\bclass\s+([A-Z]\w*)\s*\(([^)]*)\)", code):
            class_name = match.group(1)
            constructor = match.group(2)

            requirements: List[str] = []
            if re.search(r"\bFragmentActivity\b", constructor):
                requirements.append("FragmentActivity")
            if re.search(r"\bActivity\b", constructor):
                requirements.append("Activity")
            if re.search(r"\bContext\b", constructor):
                requirements.append("Context")

            result[class_name] = requirements

        return result

    def _extract_call_args(self, code: str, open_paren_index: int) -> Optional[str]:
        if open_paren_index < 0 or open_paren_index >= len(code):
            return None

        if code[open_paren_index] != "(":
            return None

        depth = 0
        start = open_paren_index + 1
        quote: Optional[str] = None
        escaped = False

        for index in range(open_paren_index, len(code)):
            char = code[index]

            if quote:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == quote:
                    quote = None
                continue

            if char in {'"', "'"}:
                quote = char
                continue

            if char == "(":
                depth += 1
                continue

            if char == ")":
                depth -= 1
                if depth == 0:
                    return code[start:index]

        return None

    def _split_top_level_args(self, args_text: str) -> List[str]:
        args: List[str] = []
        current: List[str] = []

        paren_depth = 0
        brace_depth = 0
        bracket_depth = 0
        angle_depth = 0

        quote: Optional[str] = None
        escaped = False

        for char in args_text:
            if quote:
                current.append(char)

                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == quote:
                    quote = None

                continue

            if char in {'"', "'"}:
                quote = char
                current.append(char)
                continue

            if char == "(":
                paren_depth += 1
            elif char == ")":
                paren_depth = max(0, paren_depth - 1)
            elif char == "{":
                brace_depth += 1
            elif char == "}":
                brace_depth = max(0, brace_depth - 1)
            elif char == "[":
                bracket_depth += 1
            elif char == "]":
                bracket_depth = max(0, bracket_depth - 1)
            elif char == "<":
                angle_depth += 1
            elif char == ">":
                angle_depth = max(0, angle_depth - 1)

            if (
                    char == ","
                    and paren_depth == 0
                    and brace_depth == 0
                    and bracket_depth == 0
                    and angle_depth == 0
            ):
                arg = "".join(current).strip()
                if arg:
                    args.append(arg)
                current = []
            else:
                current.append(char)

        tail = "".join(current).strip()
        if tail:
            args.append(tail)

        return args

    # ------------------------------------------------------------------
    # RESULT HELPERS
    # ------------------------------------------------------------------

    def _build_result(
            self,
            penalties: List[str],
            bonuses: List[str],
            full_code: str,
            extraction_method: str,
    ) -> Dict[str, Any]:
        fatal_count = sum(1 for penalty in penalties if penalty.startswith("FATAL"))
        warning_count = sum(1 for penalty in penalties if penalty.startswith("WARNING"))

        points = 100
        points -= fatal_count * 30
        points -= warning_count * 8

        final_points = max(0, min(100, points))

        if fatal_count > 0:
            final_points = min(final_points, 39)
        if fatal_count >= 3:
            final_points = min(final_points, 15)

        is_fatal = fatal_count > 0
        is_correct = not is_fatal and final_points >= 85

        return {
            "is_correct": is_correct,
            "score": round(final_points / 100.0, 2),
            "details": {
                "verdict": "PASS" if is_correct else "FAIL",
                "points": final_points,
                "grade": self._get_grade_label(final_points),
                "is_fatal": is_fatal,
                "stats": {
                    "good_count": len(bonuses),
                    "fatal_count": fatal_count,
                    "warning_count": warning_count,
                },
                "bonuses": bonuses,
                "penalties": penalties,
                "extracted_code_length": len(full_code),
                "extraction_method": extraction_method,
                "ios_block_found": self._find_ios_biometry_window(full_code) is not None,
            },
        }

    def _fatal(self, penalties: List[str], message: str) -> None:
        self._append_unique(penalties, f"FATAL: {message}")

    def _warning(self, penalties: List[str], message: str) -> None:
        self._append_unique(penalties, f"WARNING: {message}")

    def _bonus(self, bonuses: List[str], message: str) -> None:
        self._append_unique(bonuses, message)

    def _append_unique(self, target: List[str], message: str) -> None:
        if message not in target:
            target.append(message)

    def _get_grade_label(self, points: int) -> str:
        if points >= 90:
            return "Senior (A)"
        if points >= 70:
            return "Middle+ (B)"
        if points >= 40:
            return "Middle (C)"
        if points >= 15:
            return "Junior (D)"
        return "Trainee / Hallucination (F)"