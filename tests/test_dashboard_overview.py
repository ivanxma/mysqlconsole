import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from flask import Flask, render_template
from jinja2 import ChoiceLoader, DictLoader

from modules import dashboard_queries
from modules.dashboard_routes import register_dashboard_routes


class DashboardOverviewTests(unittest.TestCase):
    def test_usage_distinguishes_missing_counters_from_zero(self):
        with patch.object(dashboard_queries, "execute_query", side_effect=[
            [
                {"Variable_name": "Threads_connected", "Value": "10"},
                {"Variable_name": "Threads_running", "Value": "0"},
                {"Variable_name": "Uptime", "Value": "90060"},
                {"Variable_name": "Innodb_buffer_pool_bytes_data", "Value": "1024"},
            ],
            [
                {"Variable_name": "max_connections", "Value": "40"},
                {"Variable_name": "innodb_buffer_pool_size", "Value": "4096"},
                {"Variable_name": "event_scheduler", "Value": "OFF"},
            ],
        ]):
            usage = dashboard_queries.fetch_dashboard_server_usage()

        self.assertEqual(usage["connections_percent"], 25)
        self.assertEqual(usage["threads_running"], 0)
        self.assertEqual(usage["uptime"], "1d 1h 1m")
        self.assertEqual(usage["buffer_pool_percent"], 25)
        self.assertEqual(usage["buffer_pool_data"], "1.0 KiB")
        self.assertEqual(usage["event_scheduler"], "OFF")
        self.assertIsNone(usage["questions"])

    def test_overview_route_renders_inventory_and_links_to_last_hour_of_logs(self):
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / "templates"))
        app.jinja_loader = ChoiceLoader([
            DictLoader({"base.html": "{% block content %}{% endblock %}"}),
            app.jinja_loader,
        ])
        app.add_url_rule("/mysql/db-admin", endpoint="db_admin_page", view_func=lambda: "")
        overview = {
            "health_monitor": {"available": False},
            "server_usage": {
                "connections": 3, "max_connections": 20, "threads_running": 1, "event_scheduler": "ON",
                "questions": 100, "uptime": "1d 1h 1m", "connections_percent": 15,
                "buffer_pool_data": "64.0 MiB", "buffer_pool_size": "128.0 MiB", "buffer_pool_percent": 50,
                "bytes_received": "100.0 KiB", "bytes_sent": "19.0 MiB",
            },
            "host_usage": [],
            "schema_object_counts": {
                "larger_db": {"event_count": 3, "trigger_count": 4, "missing_primary_key_count": 2},
                "mysql": {"event_count": 7},
            },
            "overview_alert_rows": [
                {"priority": "Warning", "logged": "2026-12-23 12:31:00", "error_code": "MY-100001", "message": "Sample warning"},
                {"priority": "Error", "logged": "2026-12-23 12:20:00", "error_code": "MY-100002", "message": "Sample error"},
            ],
            "selected_error_log_period": {"value": "1d"},
            "server_version": "9.7.4.1-cloud",
            "server_base_version": "9.7.4-cloud",
            "total_size_label": "3.0 KiB",
        }

        def get_overview(*, sections, **filters):
            if sections == {"logs"}:
                self.assertEqual(filters["recent_error_log_period"], "1h")
                self.assertEqual(filters["recent_error_log_priorities"], ["Warning", "Error"])
            else:
                self.assertEqual(sections, {"server-database"})
            return overview

        def render_front_page(template, **context):
            return render_template(template, setup_status={"summary": "Ready"}, **context)

        def inventory():
            return [
                {
                    "database_name": name, "is_system": name == "mysql", "total_bytes": size,
                    "db_size_label": "2 KiB" if size == 2048 else "1 KiB", "base_table_count": 3,
                    "innodb_table_count": 3, "view_count": 1, "stored_procedure_count": 1, "function_count": 1,
                }
                for name, size in (("smaller_db", 1024), ("larger_db", 2048), ("mysql", 4096))
            ]

        register_dashboard_routes(app, {
            "login_required": lambda view: view,
            "render_dashboard": render_front_page,
            "fetch_server_overview": get_overview,
            "fetch_database_inventory": inventory,
            "fetch_dashboard_heatwave_summary": lambda: {},
            "normalize_error_log_priorities": lambda values: values,
            "normalize_error_log_period": dashboard_queries.normalize_error_log_period,
            "normalize_error_log_code": lambda _: "",
            "normalize_error_log_message_like": lambda _: "",
        })
        client = app.test_client()
        html = client.get("/mysql/dashboard").get_data(as_text=True)

        self.assertIn("Connection Details", html)
        self.assertIn("Server Usage", html)
        self.assertIn("Sample warning", html)
        self.assertIn("Sample error", html)
        link = html.split('>Open Filtered Logs</a>', 1)[0].rsplit('href="', 1)[1].rstrip('"')
        self.assertEqual(parse_qs(urlsplit(link.replace("&amp;", "&")).query), {
            "dashboard_tab": ["logs"], "error_period": ["1h"], "error_prio": ["Warning", "Error"],
        })
        self.assertLess(html.index('scope="row">larger_db'), html.index('scope="row">smaller_db'))
        self.assertNotIn('scope="row">mysql', html)
        self.assertIn('class="dashboard-attention">2', html)
        self.assertIn("<small>Scheduler on</small>", html)
