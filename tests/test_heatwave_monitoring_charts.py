import unittest
from decimal import Decimal
from unittest.mock import patch

from modules import monitoring_queries
from modules.query_service import quote_identifier


class HeatWaveMonitoringChartsTests(unittest.TestCase):
    def test_load_chart_classifies_statuses_and_totals_one_hundred_percent(self):
        with (
            patch.object(monitoring_queries, "fetch_table_column_lookup", return_value={
                "load_status": "LOAD_STATUS", "load_progress": "LOAD_PROGRESS",
            }),
            patch.object(monitoring_queries, "quote_identifier", side_effect=quote_identifier),
            patch.object(monitoring_queries, "execute_query", return_value=[
                {"status_value": "AVAIL_RPDGSTABSTATE", "progress_value": 100},
                {"status_value": None, "progress_value": 1},
                {"status_value": "UNAVAIL_RPDGSTABSTATE", "progress_value": 100},
            ]),
        ):
            card = monitoring_queries.build_heatwave_load_state_chart_card()

        self.assertEqual(card["kind"], "pie")
        self.assertEqual([slice_["value"] for slice_ in card["bars"]], [1, 1, 1])
        shares = [Decimal(str(slice_["percentage"])) for slice_ in card["bars"]]
        self.assertEqual(shares, [Decimal("33.4"), Decimal("33.3"), Decimal("33.3")])
        self.assertEqual(sum(shares), Decimal("100.0"))

    def test_empty_load_chart_has_no_percentages(self):
        with patch.object(monitoring_queries, "fetch_heatwave_load_distribution", return_value={
            "loaded": 0, "partial": 0, "not_loaded": 0, "source": "LOAD_STATUS",
        }):
            card = monitoring_queries.build_heatwave_load_state_chart_card()

        self.assertEqual([slice_["percentage"] for slice_ in card["bars"]], [None, None, None])

    def test_node_memory_percentages_use_each_nodes_capacity(self):
        with patch.object(monitoring_queries, "fetch_heatwave_node_memory_rows", return_value=[
            {"label": "Node 1", "memory_usage_bytes": 512, "memory_total_bytes": 1024, "baserel_memory_usage_bytes": 0, "status": "AVAIL_RNSTATE"},
            {"label": "Node 2", "memory_usage_bytes": 512, "memory_total_bytes": 2048, "baserel_memory_usage_bytes": 0, "status": ""},
            {"label": "Node 3", "memory_usage_bytes": 0, "memory_total_bytes": 2048, "baserel_memory_usage_bytes": 0, "status": ""},
            {"label": "Node 4", "memory_usage_bytes": 512, "memory_total_bytes": 0, "baserel_memory_usage_bytes": 0, "status": ""},
            {"label": "Node 5", "memory_usage_bytes": None, "memory_total_bytes": 1024, "baserel_memory_usage_bytes": 0, "status": ""},
        ]):
            card = monitoring_queries.build_heatwave_node_memory_chart_card()

        self.assertEqual(card["kind"], "capacity")
        self.assertEqual([bar["percentage"] for bar in card["bars"]], [50, 25, 0, None, None])
        self.assertEqual(card["bars"][3]["capacity"], None)
        self.assertEqual(card["bars"][4]["value"], None)
        self.assertNotIn("Cluster memory usage:", " ".join(card["details"]))
