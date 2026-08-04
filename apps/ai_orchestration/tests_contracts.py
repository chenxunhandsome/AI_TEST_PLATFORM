from __future__ import annotations

import ast
import math
import uuid
from decimal import Decimal
from enum import Enum
from pathlib import Path
from unittest import TestCase

from pydantic import ValidationError

from apps.ai_orchestration import contracts as contracts_module
from apps.ai_orchestration.contracts import (
    AIContractValidationError,
    AIErrorCode,
    CanonicalJSONError,
    ConfigurationScope,
    ContextBundleType,
    DataClassification,
    DispatchCertainty,
    InvocationIdempotencyIdentity,
    InvocationKind,
    InvocationStatus,
    LegacyCallerID,
    LLMRole,
    ModelRouteStatus,
    PromptVersionStatus,
    ProviderName,
    RetrievalTraceStatus,
    RunIdempotencyIdentity,
    RunStatus,
    RunType,
    StageIdempotencyIdentity,
    StageStatus,
    ToolApprovalRequirement,
    ToolEffectLevel,
    ToolPolicy,
    canonical_invocation_idempotency_identity,
    canonical_json_bytes,
    canonical_run_idempotency_identity,
    canonical_sha256,
    canonical_stage_idempotency_identity,
    compute_invocation_idempotency_key,
    compute_run_idempotency_key,
    compute_stage_idempotency_key,
)


PROJECT_UID = "01890f9e-4c7b-7cc2-98c4-dc0c0c07398f"
ACTOR_UID = "01890f9e-4c7c-7cc2-98c4-dc0c0c07398f"
RUN_UID = "01890f9e-4c7d-7cc2-98c4-dc0c0c07398f"
REQUEST_GROUP_UID = "01890f9e-4c7e-7cc2-98c4-dc0c0c07398f"
PROMPT_VERSION_UID = "01890f9e-4c7f-7cc2-98c4-dc0c0c07398f"
MODEL_ROUTE_UID = "01890f9e-4c80-7cc2-98c4-dc0c0c07398f"
CONTEXT_BUNDLE_UID = "01890f9e-4c81-7cc2-98c4-dc0c0c07398f"

RUN_GOLDEN_BYTES = (
    b'{"actor_uid_or_null":"01890f9e-4c7c-7cc2-98c4-dc0c0c07398f",'
    b'"client_idempotency_key_digest":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",'
    b'"input_hash":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",'
    b'"parent_run_uid_or_null":null,'
    b'"project_uid":"01890f9e-4c7b-7cc2-98c4-dc0c0c07398f",'
    b'"run_type":"testcase_generation",'
    b'"workflow_hash":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'
)
RUN_GOLDEN_HASH = "81b037b8144341f3ca3c11c468666e842c5674a6075bdf3ac410cf3c32a48dd5"

STAGE_GOLDEN_BYTES = (
    b'{"contract_hash":"ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",'
    b'"definition_hash":"dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd",'
    b'"input_hash":"eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",'
    b'"run_uid":"01890f9e-4c7d-7cc2-98c4-dc0c0c07398f",'
    b'"stage_key":"independent_review"}'
)
STAGE_GOLDEN_HASH = "a61dddb2267e825136ed95059368e7809fcd016ac059cee8f9779784e6f2fa32"

INVOCATION_GOLDEN_BYTES = (
    b'{"attempt":1,"context_bundle_uid_or_null":"01890f9e-4c81-7cc2-98c4-dc0c0c07398f",'
    b'"invocation_kind":"primary",'
    b'"messages_hash":"1111111111111111111111111111111111111111111111111111111111111111",'
    b'"model_route_uid":"01890f9e-4c80-7cc2-98c4-dc0c0c07398f",'
    b'"output_schema_hash":"2222222222222222222222222222222222222222222222222222222222222222",'
    b'"output_schema_version":"test-case-set/1.0",'
    b'"parameter_hash":"4444444444444444444444444444444444444444444444444444444444444444",'
    b'"prompt_version_uid":"01890f9e-4c7f-7cc2-98c4-dc0c0c07398f",'
    b'"request_group_uid":"01890f9e-4c7e-7cc2-98c4-dc0c0c07398f",'
    b'"role":"testcase_reviewer",'
    b'"stage_idempotency_key":"a61dddb2267e825136ed95059368e7809fcd016ac059cee8f9779784e6f2fa32",'
    b'"tool_policy_hash":"3333333333333333333333333333333333333333333333333333333333333333"}'
)
INVOCATION_GOLDEN_HASH = "06b700d675e0531f4a9cd95bc6f391db05b221ff109ae8ff981bcce875cc49e3"
DENY_ALL_POLICY_HASH = "50b2fc5835f5e182692efe1db70d9b3c90908a75d613b7b2d6309c300ebed731"


def run_identity_kwargs() -> dict[str, object]:
    return {
        "project_uid": PROJECT_UID,
        "run_type": "testcase_generation",
        "workflow_hash": "a" * 64,
        "actor_uid_or_null": ACTOR_UID,
        "parent_run_uid_or_null": None,
        "input_hash": "b" * 64,
        "client_idempotency_key_digest": "c" * 64,
    }


def stage_identity_kwargs() -> dict[str, object]:
    return {
        "run_uid": RUN_UID,
        "stage_key": "independent_review",
        "definition_hash": "d" * 64,
        "input_hash": "e" * 64,
        "contract_hash": "f" * 64,
    }


def invocation_identity_kwargs() -> dict[str, object]:
    return {
        "stage_idempotency_key": STAGE_GOLDEN_HASH,
        "request_group_uid": REQUEST_GROUP_UID,
        "invocation_kind": "primary",
        "attempt": 1,
        "role": "testcase_reviewer",
        "prompt_version_uid": PROMPT_VERSION_UID,
        "model_route_uid": MODEL_ROUTE_UID,
        "context_bundle_uid_or_null": CONTEXT_BUNDLE_UID,
        "messages_hash": "1" * 64,
        "output_schema_version": "test-case-set/1.0",
        "output_schema_hash": "2" * 64,
        "tool_policy_hash": "3" * 64,
        "parameter_hash": "4" * 64,
    }


class ClosedCodeContractTests(TestCase):
    def test_primary_closed_sets_match_dec_017_exactly(self):
        self.assertEqual(
            tuple(item.value for item in RunType),
            (
                "query_planning",
                "knowledge_extraction",
                "requirement_analysis",
                "testcase_generation",
                "testcase_review",
                "execution_planning",
                "runtime_repair",
                "exploration_charter",
                "finding_triage",
                "legacy_compatibility",
            ),
        )
        self.assertEqual(
            tuple(item.value for item in LLMRole),
            (
                "query_planner",
                "knowledge_extractor",
                "requirement_analyst",
                "testcase_designer",
                "testcase_reviewer",
                "execution_planner",
                "runtime_repair",
                "browser_agent_text",
                "exploration_charter",
                "finding_triage",
                "schema_repair",
                "api_document_extractor",
                "api_naming",
                "api_mock_data",
                "api_description",
            ),
        )
        self.assertEqual(
            tuple(item.value for item in ProviderName),
            ("internal_gpt", "anthropic"),
        )
        self.assertEqual(
            tuple(item.value for item in LegacyCallerID),
            (
                "requirement_generation",
                "ui_case_generation",
                "ui_skill_optimization",
                "api_document_extractor",
                "api_naming",
                "api_mock_data",
                "api_description",
                "browser_agent_text",
            ),
        )

    def test_all_design_status_sets_are_closed(self):
        expected = {
            RunStatus: (
                "created",
                "queued",
                "running",
                "waiting_for_user",
                "waiting_for_provider",
                "paused",
                "succeeded",
                "failed",
                "cancelled",
                "budget_exceeded",
                "dead_letter",
                "superseded",
            ),
            StageStatus: (
                "pending",
                "ready",
                "processing",
                "retry_wait",
                "waiting_input",
                "succeeded",
                "failed",
                "cancelled",
                "dead_letter",
            ),
            InvocationStatus: (
                "prepared",
                "in_flight",
                "succeeded",
                "retryable_error",
                "permanent_error",
                "unknown_outcome",
                "cancelled",
            ),
            RetrievalTraceStatus: ("succeeded", "degraded", "failed"),
            PromptVersionStatus: ("draft", "candidate", "active", "retired", "rejected"),
            ModelRouteStatus: ("candidate", "active", "disabled", "retired"),
        }
        for enum_type, values in expected.items():
            with self.subTest(enum_type=enum_type.__name__):
                self.assertEqual(tuple(item.value for item in enum_type), values)

    def test_supporting_closed_sets_match_the_contract(self):
        self.assertEqual(
            tuple(item.value for item in InvocationKind),
            ("primary", "retry", "fallback", "schema_repair"),
        )
        self.assertEqual(
            tuple(item.value for item in ContextBundleType),
            ("direct_input", "retrieval", "generation", "review", "repair", "legacy"),
        )
        self.assertEqual(
            tuple(item.value for item in DataClassification),
            ("internal", "confidential", "restricted"),
        )
        self.assertEqual(
            tuple(item.value for item in DispatchCertainty),
            ("not_sent", "accepted", "unknown"),
        )
        self.assertEqual(
            tuple(item.value for item in AIErrorCode),
            (
                "run_version_conflict",
                "stage_version_conflict",
                "configuration_invalid",
                "credential_unavailable",
                "permission_denied",
                "provider_connect_failed",
                "rate_limited",
                "provider_unavailable",
                "provider_timeout_unknown",
                "invalid_request",
                "context_limit_exceeded",
                "content_rejected",
                "schema_invalid",
                "schema_repair_failed",
                "tool_policy_violation",
                "budget_exceeded",
                "cancelled",
                "internal_error",
            ),
        )
        self.assertEqual(
            tuple(item.value for item in ToolEffectLevel),
            ("read_only", "draft_write", "reversible_write", "sensitive_write", "forbidden"),
        )
        self.assertEqual(
            tuple(item.value for item in ToolApprovalRequirement),
            ("none", "explicit"),
        )
        self.assertEqual(
            tuple(item.value for item in ConfigurationScope),
            ("platform", "project"),
        )

    def test_closed_codes_accept_enum_string_and_string_subclass(self):
        class StringSubclass(str):
            pass

        self.assertIs(RunType.parse(RunType.TESTCASE_GENERATION), RunType.TESTCASE_GENERATION)
        self.assertIs(RunType.parse("testcase_generation"), RunType.TESTCASE_GENERATION)
        self.assertIs(
            RunType.parse(StringSubclass("testcase_generation")),
            RunType.TESTCASE_GENERATION,
        )

    def test_closed_codes_reject_unknown_non_string_and_bool_without_echo(self):
        marker = "synthetic_unknown_code_marker"
        for value in (marker, True, 1, None):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(AIContractValidationError) as caught:
                    RunType.parse(value)
                self.assertNotIn(marker, str(caught.exception))

    def test_every_exported_closed_set_uses_the_same_string_and_bool_boundary(self):
        class StringSubclass(str):
            pass

        enum_types = (
            RunType,
            LLMRole,
            ProviderName,
            LegacyCallerID,
            RunStatus,
            StageStatus,
            InvocationStatus,
            RetrievalTraceStatus,
            PromptVersionStatus,
            ModelRouteStatus,
            InvocationKind,
            ContextBundleType,
            DataClassification,
            DispatchCertainty,
            ConfigurationScope,
            AIErrorCode,
            ToolEffectLevel,
            ToolApprovalRequirement,
        )
        for enum_type in enum_types:
            member = next(iter(enum_type))
            with self.subTest(enum_type=enum_type.__name__):
                self.assertIs(enum_type.parse(member.value), member)
                self.assertIs(enum_type.parse(StringSubclass(member.value)), member)
                with self.assertRaises(AIContractValidationError):
                    enum_type.parse(True)
                with self.assertRaises(AIContractValidationError):
                    enum_type.parse("unknown_closed_code")


class CanonicalJSONContractTests(TestCase):
    def test_exact_utf8_sorted_compact_bytes_and_bool_integer_distinction(self):
        value = {
            "z_values": [None, True, False, 7, -3, 1.25],
            "message": "编排契约",
        }
        expected = (
            b'{"message":"\xe7\xbc\x96\xe6\x8e\x92\xe5\xa5\x91\xe7\xba\xa6",'
            b'"z_values":[null,true,false,7,-3,1.25]}'
        )

        self.assertEqual(canonical_json_bytes(value), expected)
        self.assertEqual(canonical_sha256(value), "e1237ac5c12e7c4f07b9251aa918e91c296587f8de298f59db4135aab9eca7cb")
        self.assertNotIn(b"\\u", expected)

    def test_key_order_does_not_change_bytes_or_hash(self):
        first = {"second": 2, "first": {"z": 3, "a": 1}}
        second = {"first": {"a": 1, "z": 3}, "second": 2}

        self.assertEqual(canonical_json_bytes(first), canonical_json_bytes(second))
        self.assertEqual(canonical_sha256(first), canonical_sha256(second))

    def test_only_exact_json_native_types_are_accepted(self):
        class DictSubclass(dict):
            pass

        class ListSubclass(list):
            pass

        class IntegerSubclass(int):
            pass

        class StringSubclass(str):
            pass

        invalid_values = (
            {"value": (1, 2)},
            {"value": {1, 2}},
            {"value": b"bytes"},
            {"value": Decimal("1.0")},
            {"value": uuid.UUID(PROJECT_UID)},
            DictSubclass(value=1),
            ListSubclass([1]),
            IntegerSubclass(1),
            StringSubclass("text"),
            {1: "non-string-key"},
        )

        for value in invalid_values:
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(CanonicalJSONError):
                    canonical_json_bytes(value)

    def test_non_finite_numbers_are_rejected_at_any_depth(self):
        for number in (math.nan, math.inf, -math.inf):
            with self.subTest(number=repr(number)):
                with self.assertRaises(CanonicalJSONError):
                    canonical_json_bytes({"nested": [number]})

    def test_cycles_and_unencodable_text_fail_with_fixed_input_free_errors(self):
        circular: list[object] = []
        circular.append(circular)
        marker = "synthetic_input_marker"

        for value in (circular, {"text": "\ud800"}, {marker: object()}):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(CanonicalJSONError) as caught:
                    canonical_json_bytes(value)
                self.assertNotIn(marker, str(caught.exception))
                self.assertNotIn("0x", str(caught.exception))


class IdempotencyContractTests(TestCase):
    def test_run_identity_matches_exact_golden_vector(self):
        self.assertEqual(canonical_run_idempotency_identity(**run_identity_kwargs()), RUN_GOLDEN_BYTES)
        self.assertEqual(compute_run_idempotency_key(**run_identity_kwargs()), RUN_GOLDEN_HASH)

    def test_stage_identity_matches_exact_golden_vector(self):
        self.assertEqual(
            canonical_stage_idempotency_identity(**stage_identity_kwargs()),
            STAGE_GOLDEN_BYTES,
        )
        self.assertEqual(compute_stage_idempotency_key(**stage_identity_kwargs()), STAGE_GOLDEN_HASH)

    def test_invocation_identity_matches_exact_golden_vector(self):
        self.assertEqual(
            canonical_invocation_idempotency_identity(**invocation_identity_kwargs()),
            INVOCATION_GOLDEN_BYTES,
        )
        self.assertEqual(
            compute_invocation_idempotency_key(**invocation_identity_kwargs()),
            INVOCATION_GOLDEN_HASH,
        )

    def test_invocation_attempt_is_strict_positive_and_changes_the_identity(self):
        first = invocation_identity_kwargs()
        second = invocation_identity_kwargs()
        second["attempt"] = 2

        self.assertNotEqual(
            compute_invocation_idempotency_key(**first),
            compute_invocation_idempotency_key(**second),
        )
        for invalid in (0, -1, True, "1"):
            invalid_kwargs = invocation_identity_kwargs()
            invalid_kwargs["attempt"] = invalid
            with self.subTest(invalid_type=type(invalid).__name__):
                with self.assertRaises(ValidationError):
                    InvocationIdempotencyIdentity(**invalid_kwargs)

    def test_identity_models_are_strict_frozen_extra_forbid_and_normalize_codes(self):
        class StringSubclass(str):
            pass

        kwargs = run_identity_kwargs()
        kwargs["run_type"] = StringSubclass("testcase_generation")
        identity = RunIdempotencyIdentity(**kwargs)

        self.assertIs(identity.run_type, RunType.TESTCASE_GENERATION)
        self.assertIs(type(identity.project_uid), str)
        with self.assertRaises(ValidationError):
            identity.input_hash = "0" * 64
        with self.assertRaises(ValidationError):
            RunIdempotencyIdentity(**run_identity_kwargs(), unexpected=True)

    def test_identity_models_reject_bool_wrong_uuid_version_and_unknown_codes(self):
        invalid_run_values = (
            ("project_uid", True),
            ("project_uid", str(uuid.uuid4())),
            ("run_type", "unknown_run_type"),
            ("workflow_hash", True),
        )
        for field, value in invalid_run_values:
            kwargs = run_identity_kwargs()
            kwargs[field] = value
            with self.subTest(field=field, value_type=type(value).__name__):
                with self.assertRaises(ValidationError):
                    RunIdempotencyIdentity(**kwargs)

        invocation = invocation_identity_kwargs()
        invocation["role"] = True
        with self.assertRaises(ValidationError):
            InvocationIdempotencyIdentity(**invocation)

    def test_public_identity_helpers_replace_validation_details_with_safe_error(self):
        marker = "synthetic_invalid_role_marker"
        kwargs = invocation_identity_kwargs()
        kwargs["role"] = marker

        with self.assertRaises(AIContractValidationError) as caught:
            canonical_invocation_idempotency_identity(**kwargs)
        self.assertNotIn(marker, str(caught.exception))

    def test_identity_properties_use_the_same_canonical_formula(self):
        run = RunIdempotencyIdentity(**run_identity_kwargs())
        stage = StageIdempotencyIdentity(**stage_identity_kwargs())
        invocation = InvocationIdempotencyIdentity(**invocation_identity_kwargs())

        self.assertEqual(run.canonical_bytes(), RUN_GOLDEN_BYTES)
        self.assertEqual(run.idempotency_key, RUN_GOLDEN_HASH)
        self.assertEqual(stage.canonical_bytes(), STAGE_GOLDEN_BYTES)
        self.assertEqual(stage.idempotency_key, STAGE_GOLDEN_HASH)
        self.assertEqual(invocation.canonical_bytes(), INVOCATION_GOLDEN_BYTES)
        self.assertEqual(invocation.idempotency_key, INVOCATION_GOLDEN_HASH)


class ToolPolicyContractTests(TestCase):
    def test_default_policy_is_exact_deeply_immutable_deny_all(self):
        policy = ToolPolicy()

        self.assertEqual(policy.schema_version, "tool-policy/1.0")
        self.assertEqual(policy.policy_name, "deny_all")
        self.assertEqual(policy.version, "1.0")
        self.assertEqual(policy.allowed_tool_ids, ())
        self.assertEqual(policy.allowed_effect_levels, ())
        self.assertEqual(dict(policy.argument_schema_hashes), {})
        self.assertEqual(policy.max_calls, 0)
        self.assertIs(policy.approval_requirement, ToolApprovalRequirement.NONE)
        self.assertEqual(policy.policy_hash, DENY_ALL_POLICY_HASH)
        self.assertFalse(
            policy.permits(
                tool_id="knowledge.search",
                effect_level="read_only",
                argument_schema_hash="5" * 64,
                calls_already_made=0,
            )
        )
        with self.assertRaises(ValidationError):
            policy.max_calls = 1

    def test_policy_hash_is_server_derived_and_cannot_be_supplied(self):
        with self.assertRaises(ValidationError):
            ToolPolicy(policy_hash="0" * 64)

        dumped = ToolPolicy().model_dump(mode="json")
        self.assertEqual(dumped["policy_hash"], DENY_ALL_POLICY_HASH)

    def test_valid_allow_policy_normalizes_order_and_checks_every_call_dimension(self):
        policy = ToolPolicy(
            policy_name="knowledge_reader",
            version="1.0",
            allowed_tool_ids=("knowledge.search", "knowledge.fetch"),
            allowed_effect_levels=("read_only",),
            max_calls=2,
            argument_schema_hashes={
                "knowledge.search": "5" * 64,
                "knowledge.fetch": "6" * 64,
            },
            approval_requirement="none",
        )

        self.assertEqual(policy.allowed_tool_ids, ("knowledge.fetch", "knowledge.search"))
        self.assertTrue(
            policy.permits(
                tool_id="knowledge.search",
                effect_level=ToolEffectLevel.READ_ONLY,
                argument_schema_hash="5" * 64,
                calls_already_made=1,
            )
        )
        self.assertFalse(
            policy.permits(
                tool_id="knowledge.unknown",
                effect_level="read_only",
                argument_schema_hash="5" * 64,
                calls_already_made=0,
            )
        )
        self.assertFalse(
            policy.permits(
                tool_id="knowledge.search",
                effect_level="unknown_effect",
                argument_schema_hash="5" * 64,
                calls_already_made=0,
            )
        )
        self.assertFalse(
            policy.permits(
                tool_id="knowledge.search",
                effect_level="read_only",
                argument_schema_hash="7" * 64,
                calls_already_made=0,
            )
        )
        self.assertFalse(
            policy.permits(
                tool_id="knowledge.search",
                effect_level="read_only",
                argument_schema_hash="5" * 64,
                calls_already_made=2,
            )
        )
        self.assertFalse(
            policy.permits(
                tool_id="knowledge.search",
                effect_level="read_only",
                argument_schema_hash="5" * 64,
                calls_already_made=False,
            )
        )
        with self.assertRaises(TypeError):
            policy.argument_schema_hashes["knowledge.search"] = "8" * 64

    def test_explicit_approval_is_fail_closed(self):
        policy = ToolPolicy(
            policy_name="sensitive_writer",
            version="1.0",
            allowed_tool_ids=("issue.publish",),
            allowed_effect_levels=("sensitive_write",),
            max_calls=1,
            argument_schema_hashes={"issue.publish": "9" * 64},
            approval_requirement="explicit",
        )

        call = {
            "tool_id": "issue.publish",
            "effect_level": "sensitive_write",
            "argument_schema_hash": "9" * 64,
            "calls_already_made": 0,
        }
        self.assertFalse(policy.permits(**call))
        self.assertTrue(policy.permits(**call, approval_granted=True))
        self.assertFalse(policy.permits(**call, approval_granted=1))

    def test_invalid_or_unsafe_policy_shapes_are_rejected(self):
        invalid = (
            {"max_calls": False},
            {"policy_name": "Unknown Policy"},
            {
                "policy_name": "deny_all",
                "allowed_tool_ids": ("knowledge.search",),
                "allowed_effect_levels": ("read_only",),
                "max_calls": 1,
                "argument_schema_hashes": {"knowledge.search": "5" * 64},
            },
            {
                "policy_name": "bad_policy",
                "allowed_tool_ids": ("knowledge.search", "knowledge.search"),
                "allowed_effect_levels": ("read_only",),
                "max_calls": 1,
                "argument_schema_hashes": {"knowledge.search": "5" * 64},
            },
            {
                "policy_name": "bad_policy",
                "allowed_tool_ids": ("knowledge.search",),
                "allowed_effect_levels": ("forbidden",),
                "max_calls": 1,
                "argument_schema_hashes": {"knowledge.search": "5" * 64},
            },
            {
                "policy_name": "bad_policy",
                "allowed_tool_ids": ("knowledge.search",),
                "allowed_effect_levels": ("read_only",),
                "max_calls": 1,
                "argument_schema_hashes": {},
            },
            {
                "policy_name": "bad_policy",
                "allowed_tool_ids": ("knowledge.search",),
                "allowed_effect_levels": ("sensitive_write",),
                "max_calls": 1,
                "argument_schema_hashes": {"knowledge.search": "5" * 64},
                "approval_requirement": "none",
            },
        )

        for values in invalid:
            with self.subTest(fields=tuple(sorted(values))):
                with self.assertRaises(ValidationError):
                    ToolPolicy(**values)

    def test_unknown_noop_policy_still_fails_closed(self):
        policy = ToolPolicy(policy_name="future_policy", version="1.0")
        self.assertFalse(
            policy.permits(
                tool_id="future.tool",
                effect_level="read_only",
                argument_schema_hash="a" * 64,
                calls_already_made=0,
            )
        )


class PureModuleBoundaryTests(TestCase):
    def test_contract_module_imports_no_framework_model_provider_network_or_logging_code(self):
        source_path = Path(contracts_module.__file__).resolve()
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        imported_roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_roots.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".", 1)[0])

        self.assertTrue(
            imported_roots.isdisjoint(
                {
                    "anthropic",
                    "django",
                    "httpx",
                    "logging",
                    "openai",
                    "requests",
                    "socket",
                    "urllib",
                }
            ),
            imported_roots,
        )

    def test_contract_classes_are_pydantic_values_not_django_models(self):
        for contract in (
            RunIdempotencyIdentity,
            StageIdempotencyIdentity,
            InvocationIdempotencyIdentity,
            ToolPolicy,
        ):
            with self.subTest(contract=contract.__name__):
                self.assertFalse(any(base.__module__.startswith("django.db") for base in contract.__mro__))


if __name__ == "__main__":
    import unittest

    unittest.main()
