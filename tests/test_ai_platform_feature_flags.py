from types import SimpleNamespace

from django.core.checks import Tags, run_checks
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from backend.feature_flags import (
    DEFAULT_FEATURE_FLAGS,
    FEATURE_FLAG_DEFINITIONS,
    FEATURE_FLAG_ENV_NAMES,
    InvalidFeatureFlagValue,
    InvalidKnowledgeIngestionSetting,
    InvalidQdrantRetrievalSetting,
    HYBRID_RETRIEVAL_V2_READ_ENV,
    KNOWLEDGE_INGESTION_V2_READ_ENV,
    KNOWLEDGE_INGESTION_V2_WRITE_ENV,
    QDRANT_PROJECTION_V1_WRITE_ENV,
    check_ai_platform_feature_flags,
    configured_knowledge_ingestion_v2,
    configured_qdrant_retrieval_v2,
    configured_feature_flags,
    feature_enabled,
    load_knowledge_ingestion_v2,
    load_qdrant_retrieval_v2,
    load_feature_flags,
    parse_feature_flag,
    validate_feature_flag_definitions,
    validate_feature_flag_mapping,
    validate_knowledge_ingestion_v2_configuration,
    validate_qdrant_retrieval_v2_configuration,
)


EXPECTED_FLAGS = {
    'knowledge_api': 'TESTHUB_AI_KNOWLEDGE_API_ENABLED',
    'ai_orchestration': 'TESTHUB_AI_ORCHESTRATION_ENABLED',
    'upload_ingestion': 'TESTHUB_AI_UPLOAD_INGESTION_ENABLED',
    'confluence_ingestion': 'TESTHUB_AI_CONFLUENCE_INGESTION_ENABLED',
    'jira_ingestion': 'TESTHUB_AI_JIRA_INGESTION_ENABLED',
    'synapsert_ingestion': 'TESTHUB_AI_SYNAPSERT_INGESTION_ENABLED',
    'qdrant_retrieval': 'TESTHUB_AI_QDRANT_RETRIEVAL_ENABLED',
    'neo4j_knowledge_graph': 'TESTHUB_AI_NEO4J_KNOWLEDGE_GRAPH_ENABLED',
    'requirement_analysis_v2': 'TESTHUB_AI_REQUIREMENT_ANALYSIS_V2_ENABLED',
    'ui_graph_v2': 'TESTHUB_AI_UI_GRAPH_V2_ENABLED',
    'test_compiler': 'TESTHUB_AI_TEST_COMPILER_ENABLED',
    'exploration': 'TESTHUB_AI_EXPLORATION_ENABLED',
}


class AIPlatformFeatureFlagTests(SimpleTestCase):
    def test_exact_twelve_flag_contract_defaults_off(self):
        flags = load_feature_flags(lambda name: None)

        self.assertEqual(len(FEATURE_FLAG_DEFINITIONS), 12)
        self.assertEqual(dict(FEATURE_FLAG_ENV_NAMES), EXPECTED_FLAGS)
        self.assertEqual(validate_feature_flag_definitions(), [])
        self.assertEqual(flags, dict(DEFAULT_FEATURE_FLAGS))
        self.assertFalse(any(flags.values()))

    def test_boolean_parser_accepts_only_booleans_and_true_false_literals(self):
        for value in (True, 'true', 'TRUE', ' true '):
            with self.subTest(value=value):
                self.assertIs(parse_feature_flag(value, setting_name='FLAG'), True)
        for value in (False, None, 'false', 'FALSE', ' false '):
            with self.subTest(value=value):
                self.assertIs(parse_feature_flag(value, setting_name='FLAG'), False)

    def test_boolean_parser_rejects_blank_aliases_numbers_and_other_types(self):
        for value in ('', ' ', '1', '0', 'yes', 'no', 'on', 'off', 'enabled', 1, 0, [], {}):
            with self.subTest(value=value):
                with self.assertRaises(ImproperlyConfigured):
                    parse_feature_flag(value, setting_name='FLAG')

    def test_parser_error_does_not_echo_invalid_value(self):
        invalid_value = 'secret-looking-invalid-literal'

        with self.assertRaises(ImproperlyConfigured) as raised:
            parse_feature_flag(invalid_value, setting_name='FLAG')

        self.assertNotIn(invalid_value, str(raised.exception))

    def test_loader_defers_invalid_literal_without_retaining_raw_value(self):
        invalid_env_name = EXPECTED_FLAGS['knowledge_api']
        invalid_value = 'secret-looking-invalid-literal'
        flags = load_feature_flags(
            lambda name: invalid_value if name == invalid_env_name else None
        )

        marker = flags['knowledge_api']
        self.assertEqual(marker, InvalidFeatureFlagValue(invalid_env_name))
        self.assertNotIn(invalid_value, repr(marker))
        errors = validate_feature_flag_mapping(flags)
        self.assertEqual([error_id for error_id, _ in errors], ['ai_platform.E003'])
        self.assertNotIn(invalid_value, ' '.join(message for _, message in errors))

        with override_settings(AI_PLATFORM_FEATURE_FLAGS=flags):
            with self.assertRaises(ImproperlyConfigured):
                feature_enabled('knowledge_api')

    @override_settings(AI_PLATFORM_FEATURE_FLAGS={'knowledge_api': True})
    def test_partial_settings_mapping_merges_fail_closed_defaults(self):
        flags = configured_feature_flags()

        self.assertIs(flags['knowledge_api'], True)
        self.assertIs(flags['jira_ingestion'], False)

    def test_unknown_flag_lookup_is_rejected(self):
        with self.assertRaises(KeyError):
            feature_enabled('not_a_real_flag')

    @override_settings(AI_PLATFORM_FEATURE_FLAGS={'unknown_flag': True})
    def test_registered_system_check_rejects_unknown_flag(self):
        errors = [
            error for error in run_checks(tags=[Tags.compatibility])
            if error.id.startswith('ai_platform.')
        ]

        self.assertEqual([error.id for error in errors], ['ai_platform.E002'])

    @override_settings(AI_PLATFORM_FEATURE_FLAGS={'knowledge_api': 'true'})
    def test_system_check_rejects_non_boolean_settings_value(self):
        errors = check_ai_platform_feature_flags(None)

        self.assertEqual([error.id for error in errors], ['ai_platform.E003'])

    def test_system_check_rejects_invalid_environment_marker(self):
        invalid_env_name = EXPECTED_FLAGS['knowledge_api']
        flags = load_feature_flags(
            lambda name: 'yes' if name == invalid_env_name else None
        )

        with override_settings(AI_PLATFORM_FEATURE_FLAGS=flags):
            errors = check_ai_platform_feature_flags(None)

        self.assertEqual([error.id for error in errors], ['ai_platform.E003'])

    def test_unknown_non_string_key_is_reported_without_sort_crash(self):
        errors = validate_feature_flag_mapping({1: True, 'unknown_flag': False})

        self.assertEqual([error_id for error_id, _ in errors], ['ai_platform.E002'])
        self.assertIn('non_string_key_types', errors[0][1])

    def test_definition_drift_has_stable_system_check_error(self):
        duplicated = FEATURE_FLAG_DEFINITIONS + (FEATURE_FLAG_DEFINITIONS[0],)

        errors = validate_feature_flag_definitions(duplicated)

        self.assertEqual([error_id for error_id, _ in errors], ['ai_platform.E004'])

    def test_non_mapping_settings_are_rejected(self):
        settings_obj = SimpleNamespace(AI_PLATFORM_FEATURE_FLAGS=['knowledge_api'])

        with self.assertRaises(ImproperlyConfigured):
            configured_feature_flags(settings_obj)

        with override_settings(AI_PLATFORM_FEATURE_FLAGS=['knowledge_api']):
            errors = check_ai_platform_feature_flags(None)

        self.assertEqual([error.id for error in errors], ['ai_platform.E001'])

    def test_knowledge_ingestion_secondaries_default_off_and_parse_strictly(self):
        self.assertEqual(load_knowledge_ingestion_v2(lambda _name: None), (False, False))
        configured = {
            KNOWLEDGE_INGESTION_V2_WRITE_ENV: ' TRUE ',
            KNOWLEDGE_INGESTION_V2_READ_ENV: 'false',
        }

        self.assertEqual(
            load_knowledge_ingestion_v2(configured.get),
            (True, False),
        )

    def test_invalid_knowledge_secondaries_are_value_free_and_checked(self):
        configured = {
            KNOWLEDGE_INGESTION_V2_WRITE_ENV: '',
            KNOWLEDGE_INGESTION_V2_READ_ENV: 'yes',
        }
        write, read = load_knowledge_ingestion_v2(configured.get)

        self.assertEqual(
            write,
            InvalidKnowledgeIngestionSetting(KNOWLEDGE_INGESTION_V2_WRITE_ENV),
        )
        self.assertEqual(
            read,
            InvalidKnowledgeIngestionSetting(KNOWLEDGE_INGESTION_V2_READ_ENV),
        )
        self.assertEqual(
            [item[0] for item in validate_knowledge_ingestion_v2_configuration(write, read)],
            ['ai_platform.E008', 'ai_platform.E009'],
        )
        self.assertNotIn('yes', repr((write, read)))

        with override_settings(
            KNOWLEDGE_INGESTION_V2_WRITE=write,
            KNOWLEDGE_INGESTION_V2_READ=read,
        ):
            errors = check_ai_platform_feature_flags(None)
        self.assertEqual(
            [error.id for error in errors],
            ['ai_platform.E008', 'ai_platform.E009'],
        )

    @override_settings(
        KNOWLEDGE_INGESTION_V2_WRITE=True,
        KNOWLEDGE_INGESTION_V2_READ=False,
    )
    def test_configured_knowledge_secondaries_preserve_read_write_independence(self):
        self.assertEqual(configured_knowledge_ingestion_v2(), (True, False))

    def test_qdrant_secondaries_default_off_and_parse_strictly(self):
        self.assertEqual(load_qdrant_retrieval_v2(lambda _name: None), (False, False))
        configured = {
            QDRANT_PROJECTION_V1_WRITE_ENV: 'true',
            HYBRID_RETRIEVAL_V2_READ_ENV: ' FALSE ',
        }
        self.assertEqual(load_qdrant_retrieval_v2(configured.get), (True, False))

    def test_invalid_qdrant_secondaries_are_value_free_and_checked(self):
        invalid = 'secret-looking-invalid-literal'
        configured = {
            QDRANT_PROJECTION_V1_WRITE_ENV: '',
            HYBRID_RETRIEVAL_V2_READ_ENV: invalid,
        }
        write, read = load_qdrant_retrieval_v2(configured.get)
        self.assertEqual(
            write,
            InvalidQdrantRetrievalSetting(QDRANT_PROJECTION_V1_WRITE_ENV),
        )
        self.assertEqual(
            read,
            InvalidQdrantRetrievalSetting(HYBRID_RETRIEVAL_V2_READ_ENV),
        )
        self.assertEqual(
            [item[0] for item in validate_qdrant_retrieval_v2_configuration(write, read)],
            ['ai_platform.E010', 'ai_platform.E011'],
        )
        self.assertNotIn(invalid, repr((write, read)))
        with override_settings(
            QDRANT_PROJECTION_V1_WRITE=write,
            HYBRID_RETRIEVAL_V2_READ=read,
        ):
            errors = check_ai_platform_feature_flags(None)
        self.assertEqual(
            [error.id for error in errors],
            ['ai_platform.E010', 'ai_platform.E011'],
        )

    @override_settings(
        QDRANT_PROJECTION_V1_WRITE=False,
        HYBRID_RETRIEVAL_V2_READ=True,
    )
    def test_configured_qdrant_secondaries_preserve_read_write_independence(self):
        self.assertEqual(configured_qdrant_retrieval_v2(), (False, True))
