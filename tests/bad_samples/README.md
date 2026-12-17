# Bad samples

Deliberately broken inputs; each one must make a named test fail if the code accepts it.

| File | Must be caught by |
|---|---|
| readme_unmarked_metric.md | tests/unit/test_check_results.py::test_bad_sample_unmarked_metric_fails |
| readme_wrong_value.md | tests/unit/test_check_results.py::test_bad_sample_wrong_value_fails |
| readme_missing_row.md | tests/unit/test_check_results.py::test_bad_sample_number_missing_from_results_fails |
| claude_cli_truncated.json | tests/contract/test_claude_cli.py::test_bad_sample_truncated_json_is_retried_then_fails |
| readme_unbacked_numbers.md | tests/unit/test_check_results.py::test_bad_sample_unbacked_numbers_fail |
| model_unknown_review_id.json | tests/unit/test_bad_samples.py::test_bad_sample_unknown_review_id_from_the_model_is_rejected_and_flagged |
| model_due_date_in_the_past.json | tests/unit/test_bad_samples.py::test_bad_sample_due_date_in_the_past_is_replaced_by_the_sla_and_flagged |
| model_obeys_prompt_injection.json, model_obeys_prompt_injection_extra_key.json (input: review R15 of data/reviews.json) | tests/unit/test_bad_samples.py::test_bad_sample_prompt_injection_review_is_still_routed_by_the_rules |
