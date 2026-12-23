import unittest

from strategy_lifecycle import evaluate_lifecycle_transition


def evidence(**overrides):
    result = {
        "evidence_complete": True,
        "independent_cluster_count": 60,
        "required_cluster_count": 48,
        "independent_validation_passed": True,
        "net_cost_validation_passed": True,
        "directional_stability_passed": True,
        "drawdown_limit_passed": True,
        "data_quality_passed": True,
        "deterioration_confirmed": False,
        "operational_safety_fault": False,
    }
    result.update(overrides)
    return result


class StrategyLifecycleTests(unittest.TestCase):
    def test_research_strategy_can_be_proposed_for_demo(self):
        result = evaluate_lifecycle_transition("RESEARCH_LAB", evidence())
        self.assertEqual(result["proposed_state"], "ACTIVE_DEMO")
        self.assertEqual(result["decision"], "PROMOTION_ELIGIBLE")

    def test_insufficient_sample_holds_without_demotion(self):
        result = evaluate_lifecycle_transition(
            "ACTIVE_DEMO",
            evidence(independent_cluster_count=12, deterioration_confirmed=True),
        )
        self.assertEqual(result["proposed_state"], "ACTIVE_DEMO")
        self.assertEqual(result["reason"], "INSUFFICIENT_EVIDENCE")

    def test_missing_gate_is_not_assumed_false_or_true(self):
        sample = evidence()
        del sample["directional_stability_passed"]
        with self.assertRaises(ValueError):
            evaluate_lifecycle_transition("RESEARCH_LAB", sample)

    def test_active_demo_demotes_only_on_explicit_fault_or_deterioration(self):
        result = evaluate_lifecycle_transition(
            "ACTIVE_DEMO", evidence(deterioration_confirmed=True)
        )
        self.assertEqual(result["proposed_state"], "SPECIAL_CASE_LAB")

    def test_special_case_returns_to_research_not_directly_to_demo(self):
        result = evaluate_lifecycle_transition("SPECIAL_CASE_LAB", evidence())
        self.assertEqual(result["proposed_state"], "RESEARCH_LAB")
        self.assertEqual(result["decision"], "REQUALIFICATION_ELIGIBLE")

    def test_transition_never_executes_orders(self):
        for state in ("RESEARCH_LAB", "ACTIVE_DEMO", "SPECIAL_CASE_LAB"):
            result = evaluate_lifecycle_transition(state, evidence())
            self.assertTrue(result["research_only"])
            self.assertFalse(result["execution_enabled"])
            self.assertFalse(result["orders_submitted"])


if __name__ == "__main__":
    unittest.main()


def test_verified_operational_fault_demotes_even_when_performance_sample_is_small():
    result = evaluate_lifecycle_transition(
        "ACTIVE_DEMO",
        evidence(independent_cluster_count=2, operational_safety_fault=True),
    )
    assert result["proposed_state"] == "SPECIAL_CASE_LAB"
    assert result["reason"] == "VERIFIED_OPERATIONAL_SAFETY_FAULT"
