# SPDX-License-Identifier: Apache-2.0
"""The fast tier: at least one violation test for every invariant, run in parallel.

Run each iteration via ``PYTHONPATH=src python3 -m tests.fast`` (dispatches to
``tests/run.py`` across worker processes; pass ``--serial`` or ``-j N`` to tune).
Run the full suite before checkpoints via ``PYTHONPATH=src python3 -m tests.run``
or ``PYTHONPATH=src python3 -m unittest discover -s tests``.

Every test in an invariant class (``test_meta.INVARIANT_CLASSES``) must appear
in either ``FAST`` or ``LEFT_FOR_THE_GATE``, and every invariant class must
have at least one entry in ``FAST`` (enforced by ``FastTierHoldsEveryInvariant``).
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

TESTS = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(TESTS), "src")
for _p in (TESTS, SRC):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_meta


FAST: list[str] = [
    "test_invariants",
    "test_meta.EveryInvariantHasItsTest",
    "test_meta.TheInvariantTableIsTheMap",
    "test_meta.NoWallClockBelowTheEdge",
    "test_availability",
    "test_renderers.RenderersAgree",
    "test_renderers.ExplainingVerdict",
    "test_renderers.ReasonsAgree",
    "test_renderers.VerdictRowSaysOutcome",
    "test_renderers.BlockingTagIsStatusTag.test_each_blocking_status",
    "test_renderers.TheWalkWordsComeFromTheWalksConstants",
    "test_renderers.QualificationLineAgrees",
    "test_junit",
    "test_louder.ErrorIsLouder.test_a_fail_beside_an_error_reads_failing",
    "test_louder.ErrorIsLouder.test_a_gates_line_that_folds_a_crash_into_the_skip_is_caught",
    "test_louder.ErrorIsLouder.test_a_skipped_and_errored_verdict_is_a_crash_in_either_form",
    "test_louder.ErrorIsLouder.test_render_junit_required_or_not",
    "test_louder.ErrorIsLouder.test_render_markdown",
    "test_louder.ErrorIsLouder.test_render_terminal",
    "test_louder.ErrorIsLouder.test_every_command_is_rendered_or_says_why",
    "test_louder.ErrorIsLouder.test_the_checkers_refuse_what_they_forbid",
    "test_status_table.StatusTable",
    "test_status_table.StatusesMoveOnlyTowardUnresolved",
    "test_status_table.BlockingMembers",
    "test_status_table.ReportSectionOrder",
    "test_status_table.UnqualifiedBesideAPassIsNeverChecked.test_a_pass_beside_an_unadmitted_evaluator_is_never_checked",
    "test_status_table.UnqualifiedBesideAPassIsNeverChecked.test_a_resolver_that_lets_the_pass_win_is_caught",
    "test_vocabulary.StatusWordsAreTheGlossarys",
    "test_vocabulary.ReadyIsThePredicate",
    "test_owner.AnOwnerWrittenByHandNeverCounts.test_an_owner_counts_only_as_recorded_and_only_as_it_still_reads",
    "test_owner.AnOwnerWrittenByHandNeverCounts.test_a_compose_that_trusts_the_file_is_caught",
    "test_owner.AnOwnerWrittenByHandNeverCounts.test_the_strict_reader_accepts_owner_and_names_a_misspelling",
    "test_owner.ARecordedResultNeverOutranksTheEvaluators.test_a_status_built_from_the_result_alone_is_caught",
    "test_mutation.MutationIsSealed.test_a_conclusive_pass_reported_as_a_fail_is_caught",
    "test_mutation.MutationIsSealed.test_a_line_that_miscounts_honest_results_is_caught",
    "test_mutation.MutationIsSealed.test_a_mutation_that_aliases_the_known_good_design_is_caught",
    "test_mutation.MutationIsSealed.test_a_mutation_that_writes_into_a_pack_is_caught",
    "test_mutation.MutationIsSealed.test_a_mutation_that_writes_into_the_tree_is_caught",
    "test_mutation.MutationIsSealed.test_a_plan_that_breaks_every_type_is_caught",
    "test_mutation.MutationIsSealed.test_a_plan_that_moves_between_calls_is_caught",
    "test_mutation.MutationIsSealed.test_a_runner_that_drops_an_inconclusive_mutation_is_caught",
    "test_mutation.MutationIsSealed.test_a_runner_that_hides_its_survivors_is_caught",
    "test_mutation.MutationIsSealed.test_a_runner_that_omits_the_survivor_from_its_own_plan_is_caught",
    "test_mutation.MutationIsSealed.test_a_runner_that_plans_after_seeing_is_caught",
    "test_mutation.MutationIsSealed.test_a_survivor_reported_as_a_fail_is_caught_whatever_the_gate_returns",
    "test_mutation.MutationIsSealed.test_a_tracer_that_under_records_is_caught",
    "test_mutation.MutationIsSealed.test_a_write_then_restore_is_caught_by_the_hook",
    "test_mutation.MutationIsSealed.test_a_write_then_restore_through_a_directory_fd_is_caught",
    "test_mutation.MutationIsSealed.test_an_honest_line_in_other_words_is_held_by_its_numbers",
    "test_mutation.MutationIsSealed.test_an_inconclusive_mutation_reported_as_a_fail_is_caught",
    "test_mutation.MutationIsSealed.test_bytecode_written_into_the_tree_is_caught",
    "test_mutation.MutationIsSealed.test_every_runner_the_plan_rule_exists_for_is_caught",
    "test_mutation.MutationIsSealed.test_ignored_scratch_under_the_project_is_caught",
    "test_mutation.MutationIsSealed.test_none_conclusive_says_so",
    "test_mutation.MutationIsSealed.test_the_honest_runner_passes_every_check",
    "test_mutation.MutationIsSealed.test_the_ladder_floor_refuses_what_it_forbids",
    "test_mutation.MutationIsSealed.test_the_oracle_agrees_with_the_ground_truth",
    "test_mutation.MutationIsSealed.test_the_oracle_reads_a_gate_as_run_gate_does",
    "test_mutation.MutationIsSealed.test_the_tripwire_refuses_what_it_forbids",
    "test_digests",
    "test_strict_json",
    "test_admission.AdmissionIsDemonstrated.test_an_honest_gate_is_admitted_and_its_pass_counts",
    "test_admission.AdmissionIsDemonstrated.test_an_always_true_gate_never_yields_pass",
    "test_admission.AdmissionIsDemonstrated.test_the_second_sweep_reuses_the_control_entries",
    "test_admission.AdmissionIsDemonstrated.test_a_literal_identity_fixture_with_a_known_good_host_is_not_admitted",
    "test_admission.AdmissionIsDemonstrated.test_the_known_good_context_is_handed_nothing_of_the_live_design",
    "test_admission.AdmissionIsDemonstrated.test_a_file_the_known_good_design_reads_is_an_input_of_its_controls",
    "test_admission.AdmissionIsDemonstrated.test_force_reruns_every_control_and_a_changed_outcome_is_not_admitted",
    "test_admission.AdmissionIsDemonstrated.test_run_gate_still_returns_its_raw_verdict",
    "test_admission.AdmissionIsDemonstrated.test_a_fixture_edited_into_a_no_op_is_not_admitted_though_the_cache_would_hit",
    "test_admission.AdmissionIsDemonstrated.test_a_closure_move_with_equal_values_is_reverified_by_the_fixture_alone",
    "test_admission.AdmissionIsDemonstrated.test_a_control_value_change_reruns_the_control_and_writes_a_new_entry",
    "test_admission.AdmissionIsDemonstrated.test_a_model_edit_that_defuses_a_control_is_not_admitted",
    "test_admission.QualificationIsPaired.test_an_always_false_gate_is_unqualified_and_its_claim_a_gap",
    "test_admission.QualificationIsPaired.test_an_always_raising_gate_declared_expect_error_is_unqualified",
    "test_admission.QualificationIsPaired.test_a_known_good_crash_is_remembered_never_cached",
    "test_admission.QualificationIsPaired.test_known_bad_shown_is_a_gap",
    "test_admission.QualificationIsPaired.test_a_pass_beside_a_known_bad_shown_evaluator_is_never_checked",
    "test_admission.QualificationIsPaired.test_an_incomplete_current_entry_is_a_miss",
    "test_admission.QualificationIsPaired.test_a_hand_placed_paired_entry_that_does_not_follow_is_refused",
    "test_admission.QualificationIsPaired.test_force_reruns_both_halves_and_the_walk_over_a_forged_paired_entry",
    "test_admission.QualificationIsPaired.test_controls_reaching_it_through_different_channels_are_unqualified",
    "test_admission.QualificationIsPaired.test_a_host_key_passed_through_is_a_channel",
    "test_admission.QualificationIsPaired.test_a_gate_that_skips_its_own_known_good_is_unqualified",
    "test_admission.QualificationIsPaired.test_a_missing_tool_reads_skipped_and_runs_neither_half",
    "test_admission.QualificationIsPaired.test_entries_that_disagree_across_tiers_are_unqualified",
    "test_admission.QualificationIsPaired.test_an_unqualified_reason_never_reads_pending_after_the_fixture_code_moves",
    "test_admission.EveryConclusiveMutationMustFail.test_a_hidden_limit_is_unqualified_at_three_distances",
    "test_admission.EveryConclusiveMutationMustFail.test_a_recorded_conclusive_pass_is_unqualified_wherever_the_pack_sits",
    "test_admission.EveryConclusiveMutationMustFail.test_a_temp_dir_inside_the_project_stops_the_walk_loudly",
    "test_admission.EveryConclusiveMutationMustFail.test_a_walk_error_that_does_not_repeat_is_held",
    "test_admission.EveryConclusiveMutationMustFail.test_a_walk_that_makes_no_mutation_says_why",
    "test_admission.EveryConclusiveMutationMustFail.test_an_evaluator_keyed_to_its_control_is_unqualified",
    "test_admission.EveryConclusiveMutationMustFail.test_an_evaluator_with_no_mutable_read_qualifies_on_its_controls",
    "test_admission.EveryConclusiveMutationMustFail.test_an_inconclusive_mutation_counts_neither_way",
    "test_admission.EveryConclusiveMutationMustFail.test_extra_channel_controls_outside_the_bundled_packs_are_unqualified",
    "test_admission.EveryConclusiveMutationMustFail.test_the_walk_is_aimed",
    "test_admission.EveryConclusiveMutationMustFail.test_a_project_gate_that_names_a_bundled_pack_dir_is_still_walked",
    "test_admission.QualificationIsPaired.test_a_file_only_the_known_good_half_reads_moves_the_qualification",
    "test_admission.QualificationIsPaired.test_a_tier_only_the_known_good_half_reads_picks_the_path",
    "test_admission.QualificationIsPaired.test_a_known_bad_pass_beside_a_crashed_known_good_half_is_remembered",
    "test_admission.QualificationIsPaired.test_each_unusable_or_crashed_control_is_named_in_its_own_words",
    "test_admission.TheCheckRunTakesTheQualifiedPath",
    "test_staleness.StaleIsNotCurrent.test_s20_the_first_filtered_sweep_then_an_input_change",
    "test_staleness.StaleIsNotCurrent.test_s22_a_data_file_edited_in_place_with_its_mtime_restored_and_backdated",
    "test_staleness.StaleIsNotCurrent.test_a_racy_tick_edit_is_rehashed",
    "test_staleness.StaleIsNotCurrent.test_a_subprocess_reading_an_unlisted_file_is_never_fresh",
    "test_staleness.StaleIsNotCurrent.test_a_spawned_worker_reading_a_project_file_is_never_fresh",
    "test_staleness.StaleIsNotCurrent.test_s23_a_claim_record_edit",
    "test_staleness.StaleIsNotCurrent.test_a_missing_key_that_appears",
    "test_staleness.StaleIsNotCurrent.test_a_named_file_that_appears_after_its_existence_check",
    "test_staleness.StaleIsNotCurrent.test_every_existence_and_kind_question_is_an_input",
    "test_staleness.StaleIsNotCurrent.test_a_file_whose_existence_was_checked_is_removed",
    "test_staleness.StaleIsNotCurrent.test_a_size_decided_without_opening_the_file",
    "test_staleness.StaleIsNotCurrent.test_existence_questions_outside_the_project_leave_a_gate_fresh",
    "test_staleness.StaleIsNotCurrent.test_an_environment_read_is_named_and_never_fresh",
    "test_staleness.StaleIsNotCurrent.test_a_database_read_in_c_is_an_input",
    "test_staleness.StaleIsNotCurrent.test_a_data_file_read_through_linecache_or_tokenize_is_an_input",
    "test_staleness.StaleIsNotCurrent.test_a_warm_linecache_hides_the_file",
    "test_staleness.StaleIsNotCurrent.test_s27_a_memo_shared_file_edit_stales_both_gates",
    "test_staleness.StaleIsNotCurrent.test_a_memo_shared_loader_that_follows_an_include_stales_both_gates",
    "test_staleness.StaleIsNotCurrent.test_a_gate_caching_in_the_sweep_memo_directly_is_never_a_stale_pass",
    "test_staleness.StaleIsNotCurrent.test_a_module_level_memo_keeps_its_file_an_input",
    "test_staleness.StaleIsNotCurrent.test_a_module_level_memo_left_warm_hides_the_file",
    "test_staleness.StaleIsNotCurrent.test_a_hand_edited_entry",
    "test_staleness.StaleIsNotCurrent.test_a_crash_under_force_then_a_plain_sweep_reads_errored",
    "test_staleness.StaleIsNotCurrent.test_a_measurement_at_other_inputs_never_clears_a_crash_here",
    "test_staleness.StaleIsNotCurrent.test_an_availability_skip_never_replaces_a_crash",
    "test_staleness.StaleIsNotCurrent.test_a_control_crash_is_not_erased_by_a_control_at_another_version",
    "test_staleness.StaleIsNotCurrent.test_a_pass_on_the_cheap_path_never_clears_a_crash_on_the_costlier_one",
    "test_staleness.StaleIsNotCurrent.test_a_crash_on_the_cheap_path_is_remembered_at_the_cheap_paths_inputs",
    "test_staleness.StaleIsNotCurrent.test_a_control_firing_on_the_cheap_path_never_clears_its_crash_on_the_costlier_one",
    "test_staleness.StaleIsNotCurrent.test_a_control_firing_on_the_costlier_path_never_clears_its_crash_on_the_cheap_one",
    "test_staleness.StaleIsNotCurrent.test_a_control_crash_on_a_path_this_check_does_not_run_is_its_answer",
    "test_staleness.StaleIsNotCurrent.test_a_helper_module_edit",
    "test_staleness.StaleIsNotCurrent.test_s26_a_same_second_gate_edit",
    "test_prerequisites.PrerequisiteFailureIsNeverAPass",
    "test_prerequisites.ACachedPassNeverSurvivesAFailedPrerequisite",
    "test_prerequisites.AnErroredPrerequisiteStaysLouder",
    "test_prerequisites.NeedsCycleRefused",
    "test_prerequisites.TierInversionRefused",
    "test_prerequisites.NeedsIsNotARhoEdge",
    "test_prerequisites.NeedsDeclarationsAreExact",
    "test_goalposts.APassMustMeetTheAcceptanceItRead",
    "test_goalposts.AValueOutsideTheAcceptanceIsNeverChecked.test_a_pass_outside_the_claims_condition_reads_failing",
    "test_goalposts.AValueOutsideTheAcceptanceIsNeverChecked.test_what_is_not_compared_and_what_is",
    "test_goalposts.AValueOutsideTheAcceptanceIsNeverChecked.test_a_stale_pass_counts_and_an_unqualified_one_never",
    "test_goalposts.AValueOutsideTheAcceptanceIsNeverChecked.test_a_pass_outside_its_operating_context_is_not_compared",
    "test_goalposts.AValueOutsideTheAcceptanceIsNeverChecked.test_no_registry_is_needed",
    "test_goalposts.AValueOutsideTheAcceptanceIsNeverChecked.test_a_composition_that_skips_the_comparison_reads_checked",
    "test_goalposts.AValueOutsideTheAcceptanceIsNeverChecked.test_the_explaining_verdict_is_the_one_compared",
    "test_goalposts.TheGoalpostLivesInClaims.test_no_limit_lives_in_a_bracket_gate_and_deflection_reads_c1",
    "test_goalposts.TheGoalpostLivesInClaims.test_only_a_limit_edit_invalidates_and_only_the_gate_that_reads_it",
    "test_goalposts.AGoalpostIsNeverAKey",
    "test_goalposts.AnEvaluatorStatesItsOwnUnits.test_no_shipped_or_taught_gate_echoes_the_claims_units",
    "test_goalposts.AnEvaluatorStatesItsOwnUnits.test_the_echo_is_what_the_scan_finds",
    "test_context.OutsideTheContextAPassDoesNotCount.test_the_composition_reads_gap",
    "test_context.OutsideTheContextAPassDoesNotCount.test_the_breach_rule",
    "test_context.OutsideTheContextAPassDoesNotCount.test_the_mark_is_on_passes_alone_and_idempotent",
    "test_context.OutsideTheContextAPassDoesNotCount.test_a_declared_key_its_run_never_reads_is_an_error",
    "test_context.OutsideTheContextAPassDoesNotCount.test_a_guard_outside_its_context_establishes_nothing",
    "test_context.AFailOutsideStillCounts.test_the_mark_never_launders_a_fail",
    "test_context.KnownGoodOutsideIsUnqualified.test_the_judge_reads_known_good_outside",
    "test_context.AMutationPassingOutsideStillCounts",
    "test_context.AnOwnedFallbackReadsAssumed",
    "test_records.IndexNeverDisagreesWithRecords.test_a_hand_edited_index_loses_to_the_records",
    "test_records.IndexNeverDisagreesWithRecords.test_every_record_change_reaches_the_index",
    "test_records.IndexNeverDisagreesWithRecords.test_the_build_is_deterministic",
    "test_records.IndexNeverDisagreesWithRecords.test_the_index_is_ignored_through_fnmatch",
    "test_records.IndexNeverDisagreesWithRecords.test_an_input_rewritten_in_place_drifts",
    "test_records.IndexNeverDisagreesWithRecords.test_unregistered_inputs_are_hand_dropped_evidence",
    "test_records.IndexNeverDisagreesWithRecords.test_the_index_is_written_only_when_it_changes",
    "test_records.IndexNeverDisagreesWithRecords.test_the_index_holds_no_verdict_status_or_coverage",
    "test_records.IndexNeverDisagreesWithRecords.test_the_records_digest_moves_with_a_record_and_not_with_the_index",
    "test_records.IndexNeverDisagreesWithRecords.test_a_legacy_project_gets_no_index",
    "test_records.IndexNeverDisagreesWithRecords.test_every_command_leaves_the_index_agreeing",
    "test_records.NoCommandWritesARecord.test_the_property_refuses_what_it_forbids",
    "test_records.NoCommandWritesARecord.test_check_writes_only_ignored_paths_and_new_entries",
    "test_records.NoCommandWritesARecord.test_no_command_writes_a_record_on_a_migrated_project",
    "test_records.NoCommandWritesARecord.test_round_writes_what_check_writes_and_its_round_record",
    "test_records.StrictReader",
    "test_records.LegacyLedgerMigrates.test_an_old_shape_ledger_holding_a_forged_pass_changes_no_status",
    "test_records.LegacyLedgerMigrates.test_no_migrated_legacy_verdict_can_make_pass",
    "test_packs.NegativeControlsFire",
    "test_packs.ControlsAreSealed.test_planted_unsealed_fixture_is_caught",
    "test_packs.ControlsAreSealed.test_identity_fixture_in_a_pack_is_caught",
    "test_packs.ControlsAreSealed.test_no_bundled_fixture_reads_host_params",
    "test_packs.ControlsAreSealed.test_controls_fire_without_a_host_projection",
    "test_packs.TestsTheBundledCopy",
    "test_signing.HumanChannelOnly.test_the_channel_table",
    "test_signing.HumanChannelOnly.test_planted_channels_are_caught",
    "test_signing.HumanChannelOnly.test_no_flag_sets_the_channel",
    "test_signing.HumanChannelOnly.test_a_mistyped_id_or_no_answer_writes_nothing",
    "test_signing.WhoAndWhenAreNeverTyped.test_a_parser_that_accepts_who_is_caught",
    "test_signing.WhoAndWhenAreNeverTyped.test_help_lists_neither_and_one_list_names_both",
    "test_signing.TheResultsFileIsSealedAndChained.test_a_hand_written_attribution_is_refused",
    "test_signing.TheResultsFileIsSealedAndChained.test_a_legacy_prefix_and_a_sealed_chain_read",
    "test_signing.TheResultsFileIsSealedAndChained.test_an_entry_copied_to_another_claim_does_not_verify",
    "test_signing.TheResultsFileIsSealedAndChained.test_append_keeps_every_earlier_entry_and_refuses_a_broken_file",
    "test_signing.TheResultsFileIsSealedAndChained.test_every_tampering_is_refused",
    "test_signing.TheResultsFileIsSealedAndChained.test_planted_readers_are_caught",
    "test_signing.TheResultsFileIsSealedAndChained.test_save_never_appends_an_unsealed_entry_after_a_sealed_one",
    "test_signing.TheResultsFileIsSealedAndChained.test_the_strict_reader_closes_every_key",
    "test_signing.AnOwnerOnlyThroughTheChannel.test_no_spine_module_passes_owners",
    "test_signing.AnOwnerOnlyThroughTheChannel.test_planted_owner_paths_are_caught",
    "test_physical.SignedMeansSomething.test_a_every_fact_holds",
    "test_physical.SignedMeansSomething.test_b_c_d_the_channel",
    "test_physical.SignedMeansSomething.test_e_evidence_changed_then_restored",
    "test_physical.SignedMeansSomething.test_f_no_one_recorded_it",
    "test_physical.SignedMeansSomething.test_g_a_raw_ledger_never_judges",
    "test_physical.SignedMeansSomething.test_i_the_claim_half_moved",
    "test_physical.SignedMeansSomething.test_j_a_measured_value_its_acceptance_refutes",
    "test_physical.APhysicalFailNeverLosesItsPowerToFail.test_in_process_every_fail_counts",
    "test_physical.AContradictionGoesOnTheEvaluatorsTrackRecord.test_in_process_only_a_counted_current_pass_is_contradicted",
    "test_physical.AnExpertJudgmentStaysWithItsAuthority.test_in_process_the_rows",
    "test_physical.TheCheckedSectionHoldsOnlyBoundResults.test_in_process_rows",
    "test_physical.AMovedArticleReadsStale.test_in_process_a_nudge_moves_the_article",
    "test_physical.RenderersAgreeOnPhysicalClaims.test_no_view_builder_skips_the_judge",
    "test_physical.RenderersAgreeOnPhysicalClaims.test_a_planted_view_builder_is_caught",
    "test_signing.HumanChannelOnly.test_the_marker_is_named",
    "test_signing.WhoAndWhenAreNeverTyped.test_the_act_and_its_flag_never_disagree",
    "test_signing.WhoAndWhenAreNeverTyped.test_a_value_that_is_not_text_is_refused",
    "test_signing.TheResultsFileIsSealedAndChained.test_every_entry_a_restore_discards_is_named",
    "test_signing.TheResultsFileIsSealedAndChained.test_planted_advice_is_caught",
    "test_signing.AnOwnerOnlyThroughTheChannel.test_a_name_with_spaces_around_it_is_the_name",
    "test_signing.AnOwnerOnlyThroughTheChannel.test_an_owner_changed_back_reads_assumed_again",
    "test_physical.SignedMeansSomething.test_k_a_limit_edited_after_a_measured_pass",
    "test_physical.APhysicalFailNeverLosesItsPowerToFail.test_in_process_a_fail_outlives_its_claim_file",
    "test_physical.AMovedArticleReadsStale.test_in_process_an_unregistered_gates_files_are_no_part_of_the_article",
    "test_physical.AContradictionGoesOnTheEvaluatorsTrackRecord.test_in_process_a_contradiction_outlives_its_claim_file",
    "test_physical.AnExpertJudgmentStaysWithItsAuthority.test_in_process_a_rewritten_judgment_is_no_judgment",
    "test_physical.AnExpertJudgmentStaysWithItsAuthority.test_in_process_a_judgments_fail_names_no_article",
    "test_physical.RenderersAgreeOnPhysicalClaims.test_the_page_groups_an_expert_judgment_apart",
    "test_priors.ShippedTextCarriesNoScenarioPrior.test_planted_terms_are_found",
    "test_export.ReadyIsOnePredicate",
    "test_export.TheBoundaryReExecutes.test_the_planted_boundaries_are_caught",
    "test_export.ACacheThatLiesIsCaughtAtTheBoundary.test_a_planted_disagreement_finder_is_caught",
    "test_export.DryRunIsTheSamePath.test_a_planted_dry_run_predicate_is_caught",
    "test_export.GoingAheadIsAPersonsDecision.test_a_record_that_drops_the_claims_is_caught",
    "test_records.TheExportRecordIsSealedAndChained",
    "test_records.MilestonesAreRecords.test_the_strict_reader",
    "test_records.MilestonesAreRecords.test_the_index_lists_milestones_and_exports",
    "test_physical.AFailIsSupersededOnlyOnAnotherExportedArticle",
    "test_physical.AResultBindsToAnExportedArticle.test_a_fail_is_charged_to_the_verdicts_sealed_at_export",
    "test_vocabulary.TheHardwareClauseIsAlwaysSaid",
    "test_fig4.TwoArticlesExactly.test_the_planted_predictions_are_caught",
    "test_physical.AResultBindsToAnExportedArticle.test_in_process_every_record_of_one_article_is_read",
    "test_louder.ErrorIsLouder.test_an_export_refusal_says_errored",
    "test_export.EveryCacheReaderSaysAsLastEvaluated.test_a_cache_reader_says_ready_as_last_evaluated",
    "test_mechanism.TheSealSurvivesTheNewSpelling.test_the_seal_form_is_pinned",
    "test_mechanism.TheSealSurvivesTheNewSpelling.test_pointers_and_expectations_are_not_sealed",
    "test_mechanism.TheMechanismMovesNoKey",
    "test_mechanism.AMechanismNeverMovesAStatus",
    "test_requirements.ARequirementIsNeverMoreResolvedThanItsClaims",
    "test_requirements.EveryReaderAgreesOnARequirement.test_the_small_world_reads_as_typed",
    "test_requirements.EveryReaderAgreesOnARequirement.test_every_channel_agrees",
    "test_requirements.EveryReaderAgreesOnARequirement.test_the_words_are_humans",
    "test_requirements.EveryReaderAgreesOnARequirement.test_the_page_takes_its_rows_from_the_producer",
    "test_requirements.EveryReaderAgreesOnARequirement.test_a_section_that_folds_statuses_itself_is_caught",
    "test_requirements.EveryReaderAgreesOnARequirement.test_a_disagreeing_claim_is_named_under_its_requirement",
    "test_requirements.EveryReaderAgreesOnARequirement.test_a_requirement_reader_that_drops_the_disagreement_is_caught",
    "test_requirements.EveryReaderAgreesOnARequirement.test_a_capped_line_names_the_worst_first",
    "test_requirements.EveryReaderAgreesOnARequirement.test_a_line_cut_in_record_order_is_caught",
    "test_requirements.EveryReaderAgreesOnARequirement.test_a_marketing_card_that_says_more_is_caught",
    "test_requirements.ReadinessStaysTheClaims",
    "test_records.RequirementsAreRecords.test_the_strict_reader",
    "test_records.RequirementsAreRecords.test_a_claims_pointers",
    "test_records.RequirementsAreRecords.test_the_index_lists_them_and_names_the_problems",
    "test_records.RequirementsAreRecords.test_a_legacy_project_keeps_its_requirements",
    "test_records.RequirementsAreRecords.test_a_requirement_id_that_is_a_claim_id_is_named",
    "test_preferences.APreferenceIsAPersonsAct.test_the_person_records_it_in_their_own_shell",
    "test_preferences.APreferenceIsAPersonsAct.test_every_channel_but_the_persons_is_refused",
    "test_preferences.APreferenceIsAPersonsAct.test_each_refusal_says_why",
    "test_preferences.APreferenceIsAPersonsAct.test_who_and_when_are_refused_before_the_project_is_read",
    "test_preferences.APreferenceIsAPersonsAct.test_a_planted_prefer_that_skips_the_marker_is_caught",
    "test_preferences.APreferenceIsAPersonsAct.test_value_names_which_alternative",
    "test_preferences.ANomineeAloneNeverCounts",
    "test_preferences.ThePreferenceFileIsSealedAndChained.test_the_sealed_file_reads",
    "test_preferences.ThePreferenceFileIsSealedAndChained.test_a_hand_written_unsealed_file_is_refused",
    "test_preferences.ThePreferenceFileIsSealedAndChained.test_each_tampering_is_refused",
    "test_preferences.ThePreferenceFileIsSealedAndChained.test_the_writer_refuses_to_extend_a_broken_file",
    "test_preferences.APreferenceIsBoundToWhatThePersonRead",
    "test_returns.AConditionReadsOnlyACheckedClaim",
    "test_returns.MayReturnNeverMovesTheExitCode",
    "test_returns.EveryReaderAgreesOnAReturnCondition",
    "test_basis.ABasisNeverChangesAStatus",
    "test_basis.ABasisIsNeverAKey",
    "test_basis.ABasisNeverQualifies",
    "test_aero_openfoam.NoGuardSpeaksForTheDragArea",
    "test_aero_openfoam.TheDragAreaIsJudgedAtTheTopOfItsBand.test_the_baseline_passes_at_the_top_of_its_band",
    "test_aero_openfoam.TheDragAreaIsJudgedAtTheTopOfItsBand.test_the_control_says_the_fixtures_scale",
    "test_aero_openfoam.TheDragGateStatesItsOwnUnits",
    "test_aero_openfoam.TheDragAreasGoalpostMovesNothingElse",
    "test_aero_openfoam.ALadderRecordIsReadOnlyByItsProcess.test_another_input_byte_is_another_record",
    "test_proposers.AProposerIsNeverAnEvaluator",
    "test_proposers.ProposeWritesOnlyItsInputs.test_in_process_a_refusal_writes_nothing",
    "test_records.PreferencesAreRecords",
    "test_round.OnlyRoundWritesTheRoundRecord",
    "test_round.NothingReadsTheRoundRecordForTruth.test_the_spine_reads_it_nowhere",
    "test_round.NothingReadsTheRoundRecordForTruth.test_a_planted_reader_is_caught",
    "test_round.NothingReadsTheRoundRecordForTruth.test_a_forged_record_moves_nothing",
    "test_round.TheRoundRecordSaysWhatTheCompositionSays",
    "test_round.ABehindRoundRecordSaysSo.test_status_says_current_then_what_moved",
    "test_round.ABehindRoundRecordSaysSo.test_each_input_is_seen",
    "test_round.ABehindRoundRecordSaysSo.test_a_state_blind_to_the_cache_is_caught",
    "test_round.ABehindRoundRecordSaysSo.test_edited_unreadable_and_newer",
    "test_round.ABehindRoundRecordSaysSo.test_an_evaluator_edit_reads_behind",
    "test_round.TheRoundRecordIsByteStable.test_it_is_tracked_in_an_init_project",
    "test_round.TheRoundCommitStagesOnlyTheProjectsPaths",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_another_identity",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_a_listed_name_at_another_address",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_a_committer_people_does_not_list",
    "test_record_commands.InitStartsARepository.test_inside_a_repository_nothing_about_git_changes",
    "test_record_commands.InitStartsARepository.test_git_that_does_not_answer_starts_none",
    "test_graph.AnEdgeChangesNoStatus",
    "test_site_truth.TheSiteNeverSaysMoreThanTheResolution.test_the_bracket_and_its_variants",
    "test_site_truth.TheSiteNeverSaysMoreThanTheResolution.test_a_forced_disagreement_is_marked",
    "test_site_truth.TheSiteNeverSaysMoreThanTheResolution.test_every_eighth_seeded_ledger",
    "test_site_truth.TheSiteNeverSaysMoreThanTheResolution.test_the_checker_names_each_planted_lie",
    "test_site_truth.TheSiteNeverSaysMoreThanTheResolution.test_a_planted_producer_is_refused_whole",
    "test_site_truth.TheSiteNeverSaysMoreThanTheResolution.test_a_failing_claim_never_reads_inside_its_limit",
    "test_site_truth.TheSiteNeverSaysMoreThanTheResolution.test_the_project_group_is_held_too",
    "test_site_truth.TheSiteNeverSaysMoreThanTheResolution.test_a_counted_fail_bakes_the_fail_token",
    "test_site_truth.StampedProseIsFlaggedWhenBehind.test_a_claim_named_from_another_board_moves_the_stamp",
    "test_site_truth.StampedProseIsFlaggedWhenBehind.test_the_checker_reads_the_baked_prose",
    "test_site_truth.ANumberNoBakedFileHoldsIsFlagged.test_joined_units_and_bare_fractions_are_read",
    "test_site_truth.ANumberNoBakedFileHoldsIsFlagged.test_a_unit_must_agree_and_structure_never_matches",
    "test_site_truth.StampedProseIsFlaggedWhenBehind.test_the_brackets_text_is_current",
    "test_site_truth.StampedProseIsFlaggedWhenBehind.test_a_moved_claim_flags_its_board_and_no_other",
    "test_site_truth.StampedProseIsFlaggedWhenBehind.test_a_regroup_flags_the_board",
    "test_site_truth.StampedProseIsFlaggedWhenBehind.test_unstamped_text_is_flagged",
    "test_site_truth.StampedProseIsFlaggedWhenBehind.test_a_planted_stamp_state_is_named",
    "test_site_truth.StampedProseIsFlaggedWhenBehind.test_the_story_is_stamped_and_flagged_like_the_intro",
    "test_site_truth.ANumberNoBakedFileHoldsIsFlagged.test_the_precision_rule",
    "test_site_truth.ANumberNoBakedFileHoldsIsFlagged.test_what_is_scanned_and_what_is_not",
    "test_site_truth.ANumberNoBakedFileHoldsIsFlagged.test_the_prose_never_matches_itself",
    "test_site_truth.ANumberNoBakedFileHoldsIsFlagged.test_a_planted_matcher_is_caught",
    "test_site_truth.TheBrowserComputesNoTruth",
    "test_site_truth.NextStepsAreThePredicate",
    "test_records.GroupsAreRecords",
    "test_style",
    "test_map.TheMapIsBaked",
    "test_derivation.TheTraceIsKeyedToItsDesign.test_the_key_moves_with_what_it_is_keyed_on",
    "test_derivation.TheTraceIsKeyedToItsDesign.test_the_reader_and_the_worker_digest_the_same_files",
    "test_derivation.TheTraceIsKeyedToItsDesign.test_the_committed_trace_is_served_and_another_designs_never",
    "test_derivation.TheTraceIsKeyedToItsDesign.test_a_file_that_does_not_read_is_never_served",
    "test_derivation.TheTraceIsWrittenOnce.test_a_second_run_writes_nothing",
    "test_derivation.TheTraceIsWrittenOnce.test_other_bytes_at_its_path_are_refused_and_untouched",
    "test_derivation.AnAmberRunWritesNothing",
    "test_derivation.TheTraceBuildsInACopy.test_a_temp_directory_inside_the_project_is_refused",
    "test_derivation.APartialTraceIsNeverWritten.test_choices_alone_write_no_tracked_file",
    "test_derivation.UntracedIsNeverIndependent",
    "test_derivation.AmberChangesNoStatus.test_claims_never_imports_the_trace",
    "test_unseen.UnseenMovesNoStatus.test_its_own_cause_beside_the_same_status",
    "test_unseen.UnseenMovesNoStatus.test_ready_and_blocking_are_the_same",
    "test_unseen.UnseenMovesNoStatus.test_a_moved_gate_leads",
    "test_unseen.UnseenMovesNoStatus.test_the_all_stale_alias_is_never_unseen",
    "test_unseen.UnseenMovesNoStatus.test_a_current_gate_is_never_made_stale",
    "test_unseen.UnseenMovesNoStatus.test_a_fail_stays_failing",
    "test_derivation.AmberOnlyWhileCurrent.test_an_acceptance_edit_beside_the_committed_amber",
    "test_derivation.TheMapDrawsWhatTheTraceObserved",
    "test_derivation.AmberOnlyWhileCurrent.test_the_reason_comes_from_the_closest_file",
    "test_derivation.TheOrderIsObserved.test_a_move_the_rounding_hides_does_not_reverse_the_order",
    "test_derivation.TheMapSaysWhatTheTraceDidNotSee",
    "test_records.NoCommandWritesARecord.test_a_rewritten_or_unsealed_trace_file_is_named",
    "test_figures.EvidenceIsBoundByContent.test_a_cache_hit_never_publishes_another_runs_bytes",
    "test_figures.TheEvidenceManifestIsScratch.test_check_writes_the_manifest_only_where_git_ignores",
    "test_figures.NothingTheBuildDeletesIsLinked.test_every_href_the_page_bakes_exists_after_the_build",
    "test_figures.AFigureIsItsEntrysEvidence.test_a_render_from_another_runs_inputs_is_never_drawn",
    "test_figures.AMissingRendererMovesNoStatus.test_statuses_equal_with_absent_crashing_hanging_oversize_renderer",
    "test_figures.AFigureSaysWhichResultItIs.test_a_new_entry_with_no_renderer_reads_older",
    "test_figures.TheClaimsStatusSitsBesideEveryFigure.test_every_figure_carries_its_claims_chips",
    "test_figures.TheScaleIsAPackConstant.test_the_scale_never_moves_with_the_limit",
    "test_figures.TheScaleIsAPackConstant.test_every_aero_scale_is_a_pack_constant",
    "test_receive.TheContractIsTheRuleTable",
]


LEFT_FOR_THE_GATE: list[str] = [
    "test_aero_openfoam.TheDragAreaIsJudgedAtTheTopOfItsBand.test_a_bigger_body_lands_past_its_margin",
    "test_aero_openfoam.TheDragAreaIsJudgedAtTheTopOfItsBand.test_a_ladder_that_gives_no_band_here_is_an_error",
    "test_aero_openfoam.TheDragAreaIsJudgedAtTheTopOfItsBand.test_every_pack_default_it_judges_on_is_said",
    "test_aero_openfoam.ALadderRecordIsReadOnlyByItsProcess.test_behind_mesh_independence_it_judges_the_same_solves",
    "test_aero_openfoam.ALadderRecordIsReadOnlyByItsProcess.test_a_record_of_another_process_or_another_byte_is_never_read",
    "test_figures.EvidenceIsBoundByContent.test_an_earlier_copy_is_never_overwritten_by_another_runs_bytes",
    "test_figures.EvidenceIsBoundByContent.test_a_no_record_run_binds_nothing",
    "test_figures.EvidenceIsBoundByContent.test_an_errored_runs_evidence_never_lands_under_the_stale_entry",
    "test_figures.EvidenceIsBoundByContent.test_a_fresh_clone_keeps_the_committed_copy",
    "test_figures.EvidenceIsBoundByContent.test_a_copy_made_before_the_manifest_is_kept",
    "test_figures.TheEvidenceManifestIsScratch.test_no_record_and_controls_write_none",
    "test_figures.TheEvidenceManifestIsScratch.test_site_build_writes_only_site_and_ignored_scratch",
    "test_figures.NothingTheBuildDeletesIsLinked.test_a_prose_figure_under_assets_reads_missing",
    "test_figures.AMissingRendererMovesNoStatus.test_an_unbound_viewgen_that_crashes_keeps_its_asset",
    "test_figures.AMissingRendererMovesNoStatus.test_an_unbound_viewgen_that_is_unavailable_keeps_its_asset",
    "test_figures.AMissingRendererMovesNoStatus.test_a_committed_render_survives_a_build_without_the_tool",
    "test_figures.AFigureIsItsEntrysEvidence.test_a_forced_run_draws_its_own_entry_again",
    "test_figures.AFigureIsItsEntrysEvidence.test_inputs_that_move_during_the_render_are_discarded",
    "test_figures.AFigureIsItsEntrysEvidence.test_every_figure_path_names_its_entry",
    "test_figures.AFigureIsItsEntrysEvidence.test_a_render_naming_an_entry_the_cache_lacks_is_never_shown",
    "test_figures.AFigureIsItsEntrysEvidence.test_a_swapped_file_is_never_shown",
    "test_figures.AFigureIsItsEntrysEvidence.test_a_file_over_two_mib_is_never_written_or_linked",
    "test_figures.AFigureSaysWhichResultItIs.test_a_design_edit_reads_stale",
    "test_figures.AFigureSaysWhichResultItIs.test_a_planted_currency_is_refused",
    "test_figures.AFigureSaysWhichResultItIs.test_site_status_reads_behind_after_a_check_that_moved_only_the_entry",
    "test_figures.AFigureSaysWhichResultItIs.test_two_older_renders_after_a_merge_show_none",
    "test_figures.AFigureSaysWhichResultItIs.test_the_technical_page_says_the_same_word",
    "test_figures.AFigureSaysWhichResultItIs.test_an_older_chart_draws_its_own_run_alone",
    "test_figures.TheClaimsStatusSitsBesideEveryFigure.test_a_planted_chip_is_refused",
    "test_figures.TheClaimsStatusSitsBesideEveryFigure.test_a_missing_or_extra_claim_is_refused",
    "test_figures.TheClaimsStatusSitsBesideEveryFigure.test_a_chart_limit_and_margin_are_the_floors",
    "test_figures.TheClaimsStatusSitsBesideEveryFigure.test_a_pack_limit_in_a_chart_is_refused",
    "test_figures.TheClaimsStatusSitsBesideEveryFigure.test_a_caption_with_a_status_word_is_refused",
    "test_figures.TheScaleIsAPackConstant.test_a_scale_keyed_to_a_limit_is_refused",
    "test_figures.TheScaleIsAPackConstant.test_every_chart_number_is_in_the_evidence",
    "test_site_truth.ANumberNoBakedFileHoldsIsFlagged.test_figure_numbers_vouch_for_nothing",
    "test_figures.AFigureIsItsEntrysEvidence.test_a_digest_no_evidence_file_holds_is_never_bound",
    "test_figures.AFigureIsItsEntrysEvidence.test_a_gate_id_the_site_spells_otherwise_shows_its_figure",
    "test_figures.AFigureSaysWhichResultItIs.test_each_planted_sentence_outcome_and_digest_is_refused",
    "test_figures.AFigureSaysWhichResultItIs.test_a_bound_solid_is_never_the_hero_as_a_plain_view",
    "test_figures.TheScaleIsAPackConstant.test_a_bound_viewgen_reads_no_limit",
    "test_figures.AMissingRendererMovesNoStatus.test_a_kept_row_is_kept_only_at_the_bytes_the_build_wrote",
    "test_figures.TheScaleIsAPackConstant.test_no_scale_of_several_moves_with_the_limit",
    "test_figures.TheScaleIsAPackConstant.test_a_scale_of_several_keyed_to_a_limit_is_refused",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_a_listed_person_commits_as_themselves",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_an_email_in_another_case_is_the_same_person",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_git_does_not_list_the_changes",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_git_does_not_stage",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_a_commit_that_does_not_finish",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_no_identity",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_no_people",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_detached_head",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_a_merge_in_progress",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_a_newer_round_record",
    "test_round.RoundsCommitOnlyAsAListedPerson.test_no_repository",
    "test_record_commands.InitStartsARepository.test_outside_a_repository_it_starts_one",
    "test_record_commands.InitStartsARepository.test_no_git_starts_none",
    "test_record_commands.InitStartsARepository.test_no_identity_lists_no_one_and_says_so",
    "test_record_commands.InitStartsARepository.test_json_carries_git_and_people",
    "test_record_commands.InitStartsARepository.test_a_refused_init_starts_no_repository",
    "test_record_commands.InitStartsARepository.test_an_identity_the_reader_refuses_is_not_listed",
    "test_records.IndexNeverDisagreesWithRecords.test_the_stop_hook_leaves_the_index_agreeing",
    "test_records.IndexNeverDisagreesWithRecords.test_packs_skills_and_the_rounds_commit_leave_the_index_agreeing",
    "test_records.NoCommandWritesARecord.test_packs_skills_writes_no_record",
    "test_records.NoCommandWritesARecord.test_the_rounds_commit_writes_what_round_writes",
    "test_derivation.TheTraceBuildsInACopy.test_a_build_that_writes_beside_its_model_writes_in_its_copy",
    "test_derivation.TheTraceBuildsInACopy.test_a_build_that_writes_into_the_project_is_refused_and_named",
    "test_derivation.TheTraceBuildsInACopy.test_the_model_runs_from_its_copy",
    "test_derivation.TheTraceIsWrittenOnce.test_one_worker_and_three_give_the_committed_bytes",
    "test_derivation.APartialTraceIsNeverWritten.test_a_timeout_leaves_no_file_and_a_resume_completes",
    "test_derivation.APartialTraceIsNeverWritten.test_a_raise_that_differs_alone_is_incomplete",
    "test_derivation.APartialTraceIsNeverWritten.test_round_does_not_start_again_after_an_incomplete_background_run",
    "test_derivation.AmberChangesNoStatus.test_nothing_moves_without_it",
    "test_derivation.AmberChangesNoStatus.test_it_flips",
    "test_derivation.AmberChangesNoStatus.test_a_confirmed_assumption_carries_no_amber",
    "test_derivation.AmberOnlyWhileCurrent.test_an_acceptance_edit",
    "test_derivation.AmberOnlyWhileCurrent.test_a_gate_edit",
    "test_derivation.AmberOnlyWhileCurrent.test_a_choice_edit",
    "test_derivation.TheTraceIsKeyedToItsDesign.test_data_build_reads_is_in_the_key",
    "test_derivation.APartialTraceIsNeverWritten.test_an_environmental_raise_is_never_kept",
    "test_derivation.APartialTraceIsNeverWritten.test_a_raise_confirmed_alone_is_kept",
    "test_derivation.APartialTraceIsNeverWritten.test_a_nudge_that_writes_into_the_project_leaves_no_row",
    "test_derivation.APartialTraceIsNeverWritten.test_a_worker_that_dies_leaves_no_file",
    "test_derivation.AmberOnlyWhileCurrent.test_a_retrace_after_an_acceptance_edit_runs_again",
    "test_records.NoCommandWritesARecord.test_model_trace_writes_only_new_whole_trace_files",
    "test_site_truth.TheSiteNeverSaysMoreThanTheResolution.test_a_hand_edit_reads_edited_by_hand",
    "test_site_truth.TheSiteNeverSaysMoreThanTheResolution.test_the_map_and_the_round_record_agree",
    "test_site_truth.StampedProseIsFlaggedWhenBehind.test_site_stamp_writes_only_the_as_of_line",
    "test_site_truth.ANumberNoBakedFileHoldsIsFlagged.test_through_a_build",
    "test_site_truth.ANumberNoBakedFileHoldsIsFlagged.test_an_asset_the_build_removes_vouches_for_nothing",
    "test_site_truth.StampedProseIsFlaggedWhenBehind.test_site_stamp_stamps_a_named_claim_too",
    "test_records.NoCommandWritesARecord.test_round_with_a_site_writes_no_record",
    "test_records.IndexNeverDisagreesWithRecords.test_round_leaves_the_index_agreeing",
    "test_louder.ErrorIsLouder.test_round",
    "test_export.EveryCacheReaderSaysAsLastEvaluated.test_the_round_paragraph",
    "test_round.NothingReadsTheRoundRecordForTruth.test_check_and_export_ignore_a_forged_record",
    "test_round.ABehindRoundRecordSaysSo.test_doctor_says_what_status_says",
    "test_preferences.APreferenceIsAPersonsAct.test_a_pty_records_it_end_to_end",
    "test_preferences.APreferenceIsAPersonsAct.test_the_markers_end_to_end",
    "test_preferences.ThePreferenceFileIsSealedAndChained.test_a_committed_tamper_names_the_commit_to_restore",
    "test_preferences.APreferenceIsAPersonsAct.test_a_planted_prefer_that_writes_more_is_caught",
    "test_preferences.ThePreferenceFileIsSealedAndChained.test_the_only_writer_is_append_sealed",
    "test_proposers.ProposeWritesOnlyItsInputs.test_two_files_two_records",
    "test_proposers.ProposeWritesOnlyItsInputs.test_each_failure_ingests_nothing",
    "test_proposers.ProposeWritesOnlyItsInputs.test_an_unknown_proposer_is_refused",
    "test_proposers.ProposeWritesOnlyItsInputs.test_ingest_proposer_records_it_on_a_new_record_only",
    "test_proposers.ProposeWritesOnlyItsInputs.test_ignored_scratch_is_not_outside",
    "test_proposers.ProposeWritesOnlyItsInputs.test_its_own_flags_never_reach_the_script",
    "test_records.NoCommandWritesARecord.test_the_phase_2_writers_write_their_one_record",
    "test_mechanism.TheSealSurvivesTheNewSpelling.test_a_recorded_pass_stays_bound_across_the_rewrite",
    "test_requirements.EveryReaderAgreesOnARequirement.test_the_bracket_end_to_end",
    "test_records.RequirementsAreRecords.test_doctor_fails_on_a_dangling_pointer",
    "test_louder.ErrorIsLouder.test_check_json",
    "test_louder.ErrorIsLouder.test_check_junit",
    "test_louder.ErrorIsLouder.test_check_output",
    "test_louder.ErrorIsLouder.test_claim_list",
    "test_louder.ErrorIsLouder.test_claim_physical",
    "test_louder.ErrorIsLouder.test_counts_say_skipped_with_errored_apart",
    "test_louder.ErrorIsLouder.test_doctor",
    "test_louder.ErrorIsLouder.test_gate_show",
    "test_louder.ErrorIsLouder.test_reason_leads_with_errored",
    "test_louder.ErrorIsLouder.test_report",
    "test_louder.ErrorIsLouder.test_site_state",
    "test_louder.ErrorIsLouder.test_status",
    "test_louder.ErrorIsLouder.test_the_fixture_is_what_it_says",
    "test_louder.ErrorIsLouder.test_why_and_claim_show",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_no_op_fixture_is_not_admitted_though_the_cache_would_hit",
    "test_admission.AdmissionIsDemonstrated.test_cli_an_always_true_gate_is_never_pass",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_logger_with_no_honest_past_is_refused_by_check",
    "test_admission.AdmissionIsDemonstrated.test_cli_identity_fixtures_for_deflection_are_not_admitted",
    "test_staleness.StaleIsNotCurrent.test_s20_cli_a_filtered_first_check_then_an_input_change",
    "test_staleness.StaleIsNotCurrent.test_s21_cli_a_model_that_does_not_load_proves_nothing",
    "test_staleness.StaleIsNotCurrent.test_s32_cli_a_dry_check_leaves_a_moved_gate_stale",
    "test_owner.AnOwnerWrittenByHandNeverCounts.test_every_channel_reads_gap_with_the_unattributed_reason",
    "test_owner.AnOwnerWrittenByHandNeverCounts.test_no_command_writes_the_owner",
    "test_owner.AnOwnerWrittenByHandNeverCounts.test_the_channel_checks_refuse_what_they_forbid",
    "test_status_table.UnqualifiedBesideAPassIsNeverChecked.test_a_refused_evaluator_beside_a_pass_end_to_end",
    "test_status_table.UnqualifiedBesideAPassIsNeverChecked.test_the_end_to_end_checks_refuse_what_they_forbid",
    "test_signing.HumanChannelOnly.test_a_pass_typed_in_a_persons_shell_counts",
    "test_signing.HumanChannelOnly.test_an_agents_pass_is_recorded_and_settles_nothing",
    "test_signing.HumanChannelOnly.test_assume_off_the_terminal_is_refused",
    "test_signing.WhoAndWhenAreNeverTyped.test_every_value_is_refused_before_the_project_is_read",
    "test_signing.WhoAndWhenAreNeverTyped.test_no_identity_records_nothing",
    "test_signing.WhoAndWhenAreNeverTyped.test_who_is_the_git_identity",
    "test_signing.TheResultsFileIsSealedAndChained.test_a_fix_that_would_discard_an_uncommitted_fail_names_it",
    "test_signing.TheResultsFileIsSealedAndChained.test_doctor_names_a_refused_file_and_answers",
    "test_signing.AnOwnerOnlyThroughTheChannel.test_a_fallback_owner_reads_assumed_outside_the_context",
    "test_signing.AnOwnerOnlyThroughTheChannel.test_every_edit_after_unattributes_it",
    "test_signing.AnOwnerOnlyThroughTheChannel.test_someone_else_cannot_record_the_owner",
    "test_signing.AnOwnerOnlyThroughTheChannel.test_the_owner_records_it_and_every_channel_reads_assumed",
    "test_physical.SignedMeansSomething.test_end_to_end_a_typed_pass_reads_checked_everywhere",
    "test_physical.SignedMeansSomething.test_h_a_covering_fail_outranks_a_counting_pass",
    "test_physical.APhysicalFailNeverLosesItsPowerToFail.test_a_nudge_and_a_pass_on_the_new_article_leave_it_failing",
    "test_physical.APhysicalFailNeverLosesItsPowerToFail.test_every_channel_and_every_edit",
    "test_physical.APhysicalFailNeverLosesItsPowerToFail.test_planted_laundering_is_caught",
    "test_physical.AContradictionGoesOnTheEvaluatorsTrackRecord.test_a_contradiction_is_recorded_and_shown",
    "test_physical.AContradictionGoesOnTheEvaluatorsTrackRecord.test_an_agents_fail_is_a_contradiction_shown_with_its_channel",
    "test_physical.AContradictionGoesOnTheEvaluatorsTrackRecord.test_controls_record_no_contradiction",
    "test_physical.AnExpertJudgmentStaysWithItsAuthority.test_a_physical_judgment_needs_its_evidence",
    "test_physical.AnExpertJudgmentStaysWithItsAuthority.test_an_agents_judgment_does_not_count_and_a_fail_does",
    "test_physical.AnExpertJudgmentStaysWithItsAuthority.test_only_the_authority_settles_it",
    "test_physical.AnExpertJudgmentStaysWithItsAuthority.test_planted_compositions_are_caught",
    "test_physical.AnExpertJudgmentStaysWithItsAuthority.test_the_rows",
    "test_physical.TheCheckedSectionHoldsOnlyBoundResults.test_a_section_that_lists_every_pass_is_caught",
    "test_physical.TheCheckedSectionHoldsOnlyBoundResults.test_checked_rows_and_exactly_one_section",
    "test_physical.AMovedArticleReadsStale.test_a_derived_value_moved_by_the_model_reads_stale",
    "test_physical.AMovedArticleReadsStale.test_a_file_the_design_names_is_part_of_the_article",
    "test_physical.AMovedArticleReadsStale.test_a_nudge_reads_stale_and_names_the_article",
    "test_physical.AMovedArticleReadsStale.test_moved_evidence_never_hides_a_moved_article",
    "test_physical.AMovedArticleReadsStale.test_planted_judges_are_caught",
    "test_physical.AMovedArticleReadsStale.test_the_all_stale_override_stales_a_counted_pass",
    "test_physical.AMovedArticleReadsStale.test_the_article_leads_an_invalidated_evaluator",
    "test_physical.AMovedArticleReadsStale.test_the_claim_moved_and_the_model_not_loading",
    "test_physical.AMovedArticleReadsStale.test_what_the_article_was_not_built_from_moves_nothing",
    "test_signing.HumanChannelOnly.test_the_marker_is_named_end_to_end",
    "test_signing.WhoAndWhenAreNeverTyped.test_the_act_and_its_flag_end_to_end",
    "test_signing.TheResultsFileIsSealedAndChained.test_a_committed_hand_edit_is_restored_by_the_advice",
    "test_signing.AnOwnerOnlyThroughTheChannel.test_a_name_with_spaces_around_it_end_to_end",
    "test_physical.APhysicalFailNeverLosesItsPowerToFail.test_a_fail_outlives_its_claim_file_end_to_end",
    "test_physical.APhysicalFailNeverLosesItsPowerToFail.test_a_fails_changed_evidence_is_worded_as_a_fail",
    "test_physical.AMovedArticleReadsStale.test_a_pass_waits_until_every_evaluator_has_run",
    "test_physical.AContradictionGoesOnTheEvaluatorsTrackRecord.test_a_contradiction_outlives_its_claim_file_end_to_end",
    "test_physical.AnExpertJudgmentStaysWithItsAuthority.test_a_rewritten_judgment_stops_check",
    "test_physical.AnExpertJudgmentStaysWithItsAuthority.test_a_judgment_is_worded_as_one",
    "test_physical.RenderersAgreeOnPhysicalClaims.test_every_channel_reads_the_composition",
    "test_physical.RenderersAgreeOnPhysicalClaims.test_the_page_paints_only_a_counted_pass_ok",
    "test_physical.RenderersAgreeOnPhysicalClaims.test_a_verified_claim_its_standing_does_not_back_is_loud",
    "test_mutation.MutationIsSealed.test_every_mutation_entry_point_is_a_subject",
    "test_mutation.MutationIsSealed.test_the_subject_harness_holds_real_evaluators",
    "test_mutation.MutationIsSealed.test_hiding_and_type_breaking_plans_are_caught_on_real_evaluators",
    "test_mutation.MutationIsSealed.test_the_sweeps_mutation_pass_writes_nothing",
    "test_admission.EveryConclusiveMutationMustFail.test_the_budget_walks_the_value_that_moves_first",
    "test_admission.QualificationIsPaired.test_the_early_cutoff_compares_both_halves",
    "test_admission.QualificationIsPaired.test_a_value_only_a_mutated_run_reads_is_keyed",
    "test_mutation.MutationIsSealed.test_an_inconclusive_mutation_is_never_a_fail_anywhere",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_known_good_that_passes_the_live_design_through_is_not_admitted",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_control_shown_on_the_cheap_path_does_not_admit_the_costlier_one",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_control_undemonstrated_on_the_costlier_path_reads_stale_to_check_too",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_claim_edit_that_defuses_a_live_control_is_not_admitted",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_fixture_that_states_its_own_ledger_survives_a_claim_edit_unrun",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_claim_edit_under_a_known_good_ledger_moves_the_file_it_came_from",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_fixture_deriving_its_known_bad_from_live_params_is_rekeyed",
    "test_admission.AdmissionIsDemonstrated.test_cli_the_literal_identity_fixture_on_a_live_host_is_rekeyed",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_fixture_deriving_its_known_bad_from_the_live_ledger_is_rekeyed",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_fixture_that_swaps_the_model_or_the_memo_is_not_vouched_for",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_pack_asset_edit_misses_the_control_entry_and_reruns_it",
    "test_admission.AdmissionIsDemonstrated.test_cli_bytecode_in_selftest_writes_no_new_control_entry",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_config_default_edit_reverifies_every_control_by_its_fixture",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_build_edit_that_moves_a_control_input_writes_a_new_control_entry",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_module_fixture_edited_into_a_no_op_is_not_admitted",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_module_fixture_no_loader_records_is_reverified_on_every_check",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_file_a_fixture_module_reads_at_import_is_keyed",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_limit_a_gate_module_reads_at_import_is_keyed",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_known_good_that_loads_the_live_model_at_run_time_is_keyed",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_helper_a_fixture_loads_at_run_time_is_keyed",
    "test_admission.AdmissionIsDemonstrated.test_cli_a_limit_a_gate_loads_at_run_time_is_keyed",
    "test_staleness.StaleIsNotCurrent.test_s25_each_bulk_reader_top_level_and_nested",
    "test_staleness.StaleIsNotCurrent.test_s33_cli_an_unrelated_ingest_stales_nothing_and_a_read_input_its_gate",
    "test_staleness.StaleIsNotCurrent.test_cli_the_bundled_source_hygiene_sees_a_named_mo_that_appears",
    "test_staleness.StaleIsNotCurrent.test_cli_a_gate_helper_beside_the_project_is_code_not_an_instrument",
    "test_staleness.StaleIsNotCurrent.test_cli_a_gate_a_factory_makes_is_keyed_on_the_module_that_registered_it",
    "test_staleness.StaleIsNotCurrent.test_cli_a_pass_from_the_cheap_path_is_never_served_to_a_costlier_tier",
    "test_staleness.StaleIsNotCurrent.test_cli_a_forced_cheap_run_never_lays_its_pass_over_the_costlier_fail",
    "test_staleness.StaleIsNotCurrent.test_cli_a_pass_at_other_inputs_never_clears_a_crash_here",
    "test_records.NoCommandWritesARecord.test_no_command_writes_a_record_on_a_legacy_project",
    "test_records.NoCommandWritesARecord.test_check_on_a_legacy_project_writes_only_the_migration",
    "test_records.NoCommandWritesARecord.test_round_on_a_legacy_project_writes_only_the_migration",
    "test_records.NoCommandWritesARecord.test_a_shim_on_a_legacy_project_writes_the_migration_and_its_record",
    "test_records.IndexNeverDisagreesWithRecords.test_a_migration_leaves_the_index_agreeing",
    "test_records.NoCommandWritesARecord.test_the_site_text_commands_write_no_record",
    "test_records.IndexNeverDisagreesWithRecords.test_the_site_text_commands_leave_the_index_agreeing",
    "test_goalposts.TheGoalpostLivesInClaims.test_a_relaxed_goalpost_reads_checked_and_runs_no_control",
    "test_goalposts.TheGoalpostLivesInClaims.test_a_tightened_goalpost_fails_and_stays_qualified",
    "test_goalposts.TheGoalpostLivesInClaims.test_the_control_entry_does_not_move_with_the_goalpost",
    "test_goalposts.AValueOutsideTheAcceptanceIsNeverChecked.test_every_channel_reads_failing_on_the_bracket",
    "test_context.OutsideTheContextAPassDoesNotCount.test_every_channel_reads_gap_and_without_the_context_checked",
    "test_context.OutsideTheContextAPassDoesNotCount.test_a_model_that_does_not_load_reads_stale",
    "test_context.AFailOutsideStillCounts.test_a_fail_outside_is_failing_and_stays_so_when_invalidated",
    "test_context.KnownGoodOutsideIsUnqualified.test_a_known_good_outside_is_unqualified_and_inside_qualified",
    "test_goalposts.AnEvaluatorStatesItsOwnUnits.test_a_claim_in_other_units_is_never_checked",
    "test_packs.ControlsAreSealed.test_host_claims_never_reach_a_pack_control",
    "test_export.TheBoundaryReExecutes.test_the_bracket_at_eight",
    "test_export.ACacheThatLiesIsCaughtAtTheBoundary.test_a_forged_pass_is_refused_and_the_re_run_filed",
    "test_export.TheBoundaryReExecutes.test_a_prerequisite_covering_no_required_claim_is_re_run",
    "test_export.ACacheThatLiesIsCaughtAtTheBoundary.test_no_go_ahead_covers_it_after_the_first_refusal",
    "test_export.ACacheThatLiesIsCaughtAtTheBoundary.test_a_forgery_under_foreign_instruments_is_refused",
    "test_export.DryRunIsTheSamePath.test_at_seven_eight_and_forged",
    "test_export.DryRunIsTheSamePath.test_the_text_differs_only_in_the_outcome_line",
    "test_export.DryRunIsTheSamePath.test_dry_run_says_what_the_written_export_would_refuse",
    "test_export.DryRunIsTheSamePath.test_a_generator_that_writes_under_dry_run_is_refused_and_named",
    "test_export.GoingAheadIsAPersonsDecision.test_the_channels",
    "test_export.GoingAheadIsAPersonsDecision.test_ready_needs_no_decision",
    "test_records.MilestonesAreRecords.test_export_writes_its_record_and_nothing_else",
    "test_records.MilestonesAreRecords.test_a_refused_export_files_its_re_run_and_no_record",
    "test_fig4.TwoArticlesExactly.test_both_count_at_seventy",
    "test_fig4.TwoArticlesExactly.test_the_cell_moves_the_board_alone",
    "test_fig4.TwoArticlesExactly.test_the_cavity_moves_the_enclosure_alone",
    "test_fig4.TwoArticlesExactly.test_a_change_no_generator_read_moves_neither",
    "test_fig4.TwoArticlesExactly.test_an_unregistered_read_never_under_predicts",
    "test_fig4.TwoArticlesExactly.test_each_package_carries_only_what_its_article_records",
    "test_physical.AResultBindsToAnExportedArticle.test_a_short_unknown_or_ambiguous_article_is_refused",
    "test_physical.AResultBindsToAnExportedArticle.test_a_planted_capture_from_the_current_resolution_is_caught",
    "test_physical.AResultBindsToAnExportedArticle.test_a_fail_on_an_article_two_milestones_share_is_a_contradiction",
    "test_export.TheBoundaryReExecutes.test_a_model_that_does_not_load_is_said_and_never_covered",
    "test_export.ACacheThatLiesIsCaughtAtTheBoundary.test_the_refusal_names_the_way_out_that_works",
    "test_export.DryRunIsTheSamePath.test_a_generator_that_handles_its_own_directory_builds_one_article",
    "test_export.EveryCacheReaderSaysAsLastEvaluated.test_the_milestone_report",
    "test_export.EveryCacheReaderSaysAsLastEvaluated.test_the_milestone_reports_json_is_the_milestones",
    "test_export.EveryCacheReaderSaysAsLastEvaluated.test_status_lists_each_milestone_as_last_evaluated",
    "test_export.EveryCacheReaderSaysAsLastEvaluated.test_the_project_report",
    "test_export.EveryCacheReaderSaysAsLastEvaluated.test_the_boundary_says_it_plainly",
]


def _covers(entry: str, test_id: str) -> bool:
    return test_id == entry or test_id.startswith(entry + ".")


def coverage_problems(fast: list[str], left: list[str],
                      classes: dict[str, list[str] | None]) -> list[str]:
    """What is wrong with ``fast``/``left`` against ``classes``: invariant class
    ref -> its test method names (None when the class does not resolve)."""
    problems: list[str] = []
    known: set[str] = set()
    for ref, methods in sorted(classes.items()):
        if not methods:
            problems.append(f"{ref}: does not resolve to a TestCase holding a test")
            continue
        ids = [f"{ref}.{name}" for name in methods]
        known.update(ids)
        if not any(_covers(e, i) for e in fast for i in ids):
            problems.append(f"{ref}: carries an invariant and has no test in FAST")
        for test_id in ids:
            in_fast = any(_covers(e, test_id) for e in fast)
            in_left = any(_covers(e, test_id) for e in left)
            if in_fast and in_left:
                problems.append(f"{test_id}: in both FAST and LEFT_FOR_THE_GATE")
            elif not in_fast and not in_left:
                problems.append(f"{test_id}: in an invariant class and in neither FAST "
                                f"nor LEFT_FOR_THE_GATE — decide where it runs, and why")
    for entry in left:
        if entry not in known:
            problems.append(f"{entry}: in LEFT_FOR_THE_GATE but no test of an invariant "
                            f"class — renamed, deleted, or never one")
    return problems


def _planned_but_unwritten(ref: str) -> bool:
    """A planned class whose file or class does not exist yet — the state
    `test_meta.test_planned_classes_never_skip_once_they_exist` allows. One
    whose class is written but does not import is NOT this: it resolves to
    None below and is a problem."""
    found = test_meta._class_source(ref)
    if found is None:
        return True
    source, class_name, path = found
    return test_meta._skip_findings(source, class_name, os.path.relpath(path)) is None


def _invariant_classes() -> dict[str, list[str] | None]:
    """Every class of a numbered invariant AND of a planned one: a test added to
    a planned class (MutationIsSealed, P2.0) must be placed too, or it would run
    in neither tier until someone noticed — the class is planned so that the
    rules bite from its first line, and this is one of them. A planned class not
    written yet is left out until it is, as test_meta allows (what slipped
    through the first version: a planned ref named a checkpoint ahead turned
    this tier red while test_meta, by design, stayed green). *Rejected:*
    listing a planned class in FAST by name only, which a fourth test added to
    it later slips past; requiring planned classes to exist, which makes
    planning a class a checkpoint ahead impossible."""
    loader = unittest.TestLoader()
    out: dict[str, list[str] | None] = {}
    planned = [ref for ref in test_meta._refs(test_meta.PLANNED_INVARIANT_CLASSES)
               if not _planned_but_unwritten(ref)]
    for ref in test_meta._refs(test_meta.INVARIANT_CLASSES) + planned:
        cls = test_meta._resolve(ref)
        out[ref] = list(loader.getTestCaseNames(cls)) if cls is not None else None
    return out


class FastTierHoldsEveryInvariant(unittest.TestCase):
    def test_every_invariant_test_is_placed(self):
        self.assertEqual(coverage_problems(FAST, LEFT_FOR_THE_GATE, _invariant_classes()), [])

    def test_the_map_is_not_vacuous(self):
        classes = _invariant_classes()
        self.assertGreaterEqual(len(classes), 10, sorted(classes))
        self.assertGreater(sum(len(m or []) for m in classes.values()), 100)

    # -- planted violators ------------------------------------------------- #
    CLASSES = {"test_a.Inv": ["test_x", "test_y"], "test_b.Other": ["test_z"]}

    def test_a_planted_clean_layout_is_clean(self):
        self.assertEqual(coverage_problems(["test_a.Inv.test_x", "test_b"],
                                           ["test_a.Inv.test_y"], self.CLASSES), [])

    def test_a_new_test_in_an_invariant_class_is_caught(self):
        problems = coverage_problems(["test_a.Inv.test_x", "test_b"], [], self.CLASSES)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("test_a.Inv.test_y: in an invariant class and in neither", problems[0])

    def test_an_invariant_with_nothing_fast_is_caught(self):
        problems = coverage_problems(["test_a"], ["test_b.Other.test_z"], self.CLASSES)
        self.assertEqual(problems, ["test_b.Other: carries an invariant and has no test in FAST"])

    def test_a_new_invariant_class_is_caught(self):
        classes = dict(self.CLASSES, **{"test_c.New": ["test_w"]})
        problems = coverage_problems(["test_a", "test_b"], [], classes)
        self.assertIn("test_c.New: carries an invariant and has no test in FAST", problems)

    def test_a_stale_or_doubled_entry_is_caught(self):
        problems = coverage_problems(["test_a", "test_b"],
                                     ["test_a.Inv.test_x", "test_a.Inv.test_gone"], self.CLASSES)
        self.assertIn("test_a.Inv.test_x: in both FAST and LEFT_FOR_THE_GATE", problems)
        self.assertTrue(any(p.startswith("test_a.Inv.test_gone: in LEFT_FOR_THE_GATE")
                            for p in problems), problems)

    def test_an_unresolvable_class_is_caught(self):
        problems = coverage_problems(["test_a"], [], {"test_a.Gone": None})
        self.assertEqual(problems, ["test_a.Gone: does not resolve to a TestCase holding a test"])

    def test_a_planned_class_not_yet_written_waits_until_it_is(self):
        """test_meta allows a planned class that does not exist yet, so this tier
        does too; a NUMBERED one that does not resolve stays a problem."""
        before = _invariant_classes()
        with mock.patch.dict(test_meta.PLANNED_INVARIANT_CLASSES,
                             {99: "test_no_such_module.NotWrittenYet",
                              98: "test_invariants.NotWrittenYet"}):
            self.assertEqual(_invariant_classes(), before)
            self.assertEqual(coverage_problems(FAST, LEFT_FOR_THE_GATE, _invariant_classes()),
                             [])
        with mock.patch.dict(test_meta.INVARIANT_CLASSES,
                             {99: "test_no_such_module.NotWrittenYet"}):
            self.assertIn("test_no_such_module.NotWrittenYet: does not resolve to a TestCase "
                          "holding a test",
                          coverage_problems(FAST, LEFT_FOR_THE_GATE, _invariant_classes()))


def load_tests(loader: unittest.TestLoader, standard_tests: unittest.TestSuite,
               pattern: str | None) -> unittest.TestSuite:
    """The unittest protocol: this module's own checks, then every name in FAST."""
    standard_tests.addTests(loader.loadTestsFromNames(FAST))
    return standard_tests


if __name__ == "__main__":
    if "--serial" in sys.argv or any(a.startswith(("-k", "-f", "--failfast", "--buffer", "--catch")) for a in sys.argv[1:]):
        argv = [a for a in sys.argv if a != "--serial"]
        unittest.main(argv=argv)
    else:
        import run as _runner
        raise SystemExit(_runner.main(["--fast", *sys.argv[1:]]))
