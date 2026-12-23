import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from flask import Flask, render_template
from jinja2 import ChoiceLoader, DictLoader
from mysql.connector import ProgrammingError

from modules import dashboard_queries
from modules.dashboard_routes import register_dashboard_routes


class DashboardHealthMonitorTests(unittest.TestCase):
    def test_configuration_detects_component_without_loading_reports(self):
        with (
            patch.object(dashboard_queries, "execute_query", return_value=[
                {"Variable_name": "health_monitor.disk_running", "Value": "OFF"},
                {"Variable_name": "healthXmonitor.unrelated", "Value": "ON"},
            ]) as execute,
            patch.object(dashboard_queries, "run_report_query") as run_report,
        ):
            health = dashboard_queries.fetch_dashboard_health_monitor()

        self.assertTrue(health["available"])
        self.assertEqual(health["configuration"], [{"name": "health_monitor.disk_running", "value": "OFF"}])
        execute.assert_called_once_with("SHOW GLOBAL VARIABLES LIKE %s", ["health_monitor.%"])
        run_report.assert_not_called()

    def test_detects_managed_server_from_tables_and_keeps_partial_results(self):
        snapshots = [
            {"TIMESTAMP": datetime(2026, 12, 23, 12, 3), "USE_PERCENT": 35},
            {"TIMESTAMP": datetime(2026, 12, 23, 12, 1), "USE_PERCENT": 0},
            {"TIMESTAMP": datetime(2026, 12, 23, 12, 0), "USE_PERCENT": 20},
        ]
        with (
            patch.object(dashboard_queries, "execute_query", side_effect=[
                ProgrammingError("Configuration access denied"),
                [{"table_name_value": "health_block_device"}, {"table_name_value": "health_system_memory"}],
                [{"Variable_name": "recovery_cycles", "Value": "0"}],
            ]),
            patch.object(dashboard_queries, "run_report_query", side_effect=[
                {"columns": ["TIMESTAMP", "USE_PERCENT"], "rows": snapshots},
                ProgrammingError("Memory table access denied"),
            ]) as run_report,
            patch.object(dashboard_queries, "fetch_installed_component_rows") as fetch_registry,
        ):
            health = dashboard_queries.fetch_dashboard_health_monitor(include_details=True)

        self.assertTrue(health["available"])
        self.assertEqual(health["status"], [{"name": "recovery_cycles", "value": "0"}])
        self.assertEqual(health["widgets"][0]["percent"], 35)
        self.assertEqual(health["widgets"][0]["points"], "36.00,98.00 140.00,118.00 348.00,83.00")
        self.assertIn("Memory table access denied", health["reports"][1]["report"]["error"])
        self.assertIn("ORDER BY `TIMESTAMP` DESC LIMIT 30", run_report.call_args_list[0].args[0])
        fetch_registry.assert_not_called()

    def test_component_registry_is_a_fallback_when_collectors_are_unavailable(self):
        with patch.object(dashboard_queries, "execute_query", return_value=[]):
            self.assertTrue(dashboard_queries.fetch_dashboard_health_monitor(
                installed_components=[{"component_name": "component_health_monitor"}],
            )["available"])
            self.assertFalse(dashboard_queries.fetch_dashboard_health_monitor(installed_components=[])["available"])

    def test_dashboard_route_renders_tab_and_widgets_only_when_detected(self):
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / "templates"))
        app.jinja_loader = ChoiceLoader([DictLoader({"base.html": "{% block content %}{% endblock %}"}), app.jinja_loader])
        health = {
            "available": True,
            "configuration": [{"name": "health_monitor.disk_running", "value": "ON"}],
            "widgets": [{
                "label": "Filesystem Used", "percent": 35, "points": "36,98 348,83",
                "start": "12-23 12:00:00", "end": "12-23 12:03:00",
            }],
        }

        def overview(*, sections, **_filters):
            self.assertEqual(sections, {"health-monitor"})
            return {
                "health_monitor": health,
                "selected_error_log_period": {"value": "all"},
                "server_version": "9.7.4.1-cloud",
            }

        register_dashboard_routes(app, {
            "login_required": lambda view: view,
            "render_dashboard": render_template,
            "fetch_server_overview": overview,
            "fetch_database_inventory": lambda: [],
            "fetch_dashboard_heatwave_summary": lambda: {},
            "normalize_error_log_priorities": lambda _: [],
            "normalize_error_log_period": lambda _: {"value": "all"},
            "normalize_error_log_code": lambda _: "",
            "normalize_error_log_message_like": lambda _: "",
        })
        client = app.test_client()
        present = client.get("/mysql/dashboard?dashboard_tab=health-monitor").get_data(as_text=True)
        self.assertIn('aria-selected="true" href="/mysql/dashboard?dashboard_tab=health-monitor"', present)
        self.assertIn('<meter', present)
        self.assertIn('<polyline', present)
        self.assertIn("health_monitor.disk_running", present)

        health["available"] = False
        absent = client.get("/mysql/dashboard?dashboard_tab=health-monitor").get_data(as_text=True)
        self.assertIn("Health Monitor is unavailable on this connection.", absent)
        self.assertNotIn('role="tab" aria-selected="true"', absent)
        self.assertNotIn('<meter', absent)
