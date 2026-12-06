"""Unit tests for PlainAmericanExplainer (TDD Red-Green-Refactor)."""

import unittest

from erniectrl.explainer import PlainAmericanExplainer
from erniectrl.models import (
    AccountSnapshot,
    AutoPaySchedule,
    BillStatement,
    ConsumptionInterval,
    FuelType,
    TariffAgreement,
)


class TestPlainAmericanExplainer(unittest.TestCase):
    def setUp(self) -> None:
        self.explainer = PlainAmericanExplainer()
        self.account_credit = AccountSnapshot(
            account_number="A-DEMO0001",
            balance_pence=12450,
            status="active",
            holder_name="Demo User",
            updated_at="2026-12-06T08:00:00Z",
        )
        self.account_owed = AccountSnapshot(
            account_number="A-DEMO0001",
            balance_pence=-6500,
            status="active",
            holder_name="Demo User",
            updated_at="2026-12-06T08:00:00Z",
        )
        self.autopay = AutoPaySchedule(
            account_number="A-DEMO0001",
            amount_pence=15000,
            collection_day=15,
            is_active=True,
        )
        self.tariffs = [
            TariffAgreement(
                tariff_code="E-1R-VAR-22-11-01-A",
                display_name="Flexible Octopus Electricity",
                fuel_type=FuelType.ELECTRICITY,
                unit_rate_pence=24.5,
                standing_charge_pence=60.0,
                exit_fee_pence=0,
            ),
            TariffAgreement(
                tariff_code="G-1R-VAR-22-11-01-A",
                display_name="Flexible Octopus Gas",
                fuel_type=FuelType.GAS,
                unit_rate_pence=6.2,
                standing_charge_pence=31.0,
                exit_fee_pence=0,
            ),
        ]
        self.intervals = [
            ConsumptionInterval(
                meter_id="ELEC-DEMO-01",
                fuel_type=FuelType.ELECTRICITY,
                start_at="2026-12-01T00:00:00Z",
                end_at="2026-12-01T23:59:59Z",
                kwh=10.0,
            ),
            ConsumptionInterval(
                meter_id="ELEC-DEMO-01",
                fuel_type=FuelType.ELECTRICITY,
                start_at="2026-12-02T00:00:00Z",
                end_at="2026-12-02T23:59:59Z",
                kwh=20.0,
            ),
            ConsumptionInterval(
                meter_id="GAS-DEMO-01",
                fuel_type=FuelType.GAS,
                start_at="2026-12-01T00:00:00Z",
                end_at="2026-12-01T23:59:59Z",
                kwh=30.0,
            ),
        ]
        self.bill = BillStatement(
            statement_id="BILL-2026-11",
            account_number="A-DEMO0001",
            period_start="2026-11-01",
            period_end="2026-11-30",
            amount_pence=13850,
            issued_at="2026-12-01T09:00:00Z",
        )

    def _assert_standard_shape(self, result: dict) -> None:
        self.assertIn("headline", result)
        self.assertIn("breakdown", result)
        self.assertIn("jargon_glossary", result)
        self.assertIn("details", result)
        self.assertIsInstance(result["headline"], str)
        self.assertTrue(len(result["headline"]) > 0)
        self.assertIsInstance(result["breakdown"], list)
        self.assertIsInstance(result["jargon_glossary"], dict)
        self.assertIsInstance(result["details"], dict)

    def test_explain_balance_credit_and_owed(self) -> None:
        res_credit = self.explainer.explain_balance(self.account_credit, self.autopay)
        self._assert_standard_shape(res_credit)
        self.assertIn("£124.50", res_credit["headline"])
        self.assertIn("account credit", res_credit["headline"].lower())
        self.assertTrue(any("monthly auto-pay" in b.lower() for b in res_credit["breakdown"]))

        res_owed = self.explainer.explain_balance(self.account_owed)
        self._assert_standard_shape(res_owed)
        self.assertIn("£65.00", res_owed["headline"])
        self.assertIn("amount owed", res_owed["headline"].lower())

    def test_explain_bill(self) -> None:
        res = self.explainer.explain_bill(self.bill, self.tariffs, self.autopay)
        self._assert_standard_shape(res)
        self.assertIn("£138.50", res["headline"])
        self.assertEqual(res["details"]["statement_id"], "BILL-2026-11")
        self.assertEqual(res["details"]["amount_gbp"], 138.50)

    def test_explain_usage_separates_electricity_and_gas(self) -> None:
        res = self.explainer.explain_usage(self.intervals, self.tariffs)
        self._assert_standard_shape(res)
        self.assertIn("30.00 kWh", " ".join(res["breakdown"]))
        self.assertIn("daily base fee", " ".join(res["breakdown"]).lower())
        self.assertEqual(res["details"]["electricity_kwh"], 30.0)
        self.assertEqual(res["details"]["gas_kwh"], 30.0)
        self.assertIn("peak_day", res["details"])
        self.assertIn("estimated_monthly_run_rate_gbp", res["details"])

    def test_explain_tariff(self) -> None:
        res = self.explainer.explain_tariff(self.tariffs)
        self._assert_standard_shape(res)
        joined = " ".join(res["breakdown"]).lower()
        self.assertIn("rate per kwh", joined)
        self.assertIn("daily base fee", joined)
        self.assertIn("standing charge", res["jargon_glossary"])

    def test_explain_summary(self) -> None:
        res = self.explainer.explain_summary(
            account=self.account_credit,
            intervals=self.intervals,
            tariffs=self.tariffs,
            bills=[self.bill],
            autopay=self.autopay,
        )
        self._assert_standard_shape(res)
        self.assertIn("£124.50", res["headline"])
        self.assertIn("balance_gbp", res["details"])
        self.assertIn("latest_bill_gbp", res["details"])


if __name__ == "__main__":
    unittest.main()
