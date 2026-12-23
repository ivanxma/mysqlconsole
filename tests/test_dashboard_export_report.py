import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from flask import Flask
from jinja2 import Environment, FileSystemLoader

from modules import dashboard_queries, heatwave_version_updates, monitoring_queries
from modules.dashboard_routes import register_dashboard_routes


class ReportSectionParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.section_stack = []
        self.section_headings = {}
        self.heading = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "details":
            section = attributes.get("data-report-section", "")
            self.section_stack.append(section)
            if section:
                self.section_headings.setdefault(section, [])
        elif tag in {"h2", "h3"} and self.section_stack:
            self.heading = [self.section_stack[-1], []]

    def handle_data(self, data):
        if self.heading:
            self.heading[1].append(data)

    def handle_endtag(self, tag):
        if tag in {"h2", "h3"} and self.heading:
            section, parts = self.heading
            title = "".join(parts).strip()
            if section and not title.startswith("{{"):
                self.section_headings[section].append(title)
            self.heading = None
        elif tag == "details":
            self.section_stack.pop()


class DashboardExportReportTests(unittest.TestCase):
    def test_replication_dashboard_includes_source_and_binlog_dump_views(self):
        root = Path(__file__).resolve().parent.parent
        source = (root / "templates/mysql_dashboard.html").read_text(encoding="utf-8")

        self.assertIn("Source Binary Log Status", source)
        self.assertIn("Connected Replicas", source)
        self.assertIn("Binlog Dump Threads", source)

    def test_innodb_inventory_includes_rows_and_size_labels(self):
        database_row = {
            "database_name_value": "mydb01",
            "table_name_value": "employees01",
            "engine_value": "InnoDB",
            "table_rows_value": 25,
            "data_bytes_value": 2048,
            "index_bytes_value": 1024,
            "total_bytes_value": 3072,
        }
        with patch.object(dashboard_queries, "execute_query", return_value=[database_row]) as execute_query:
            rows = dashboard_queries.fetch_dashboard_innodb_table_rows()

        self.assertIn("data_length", execute_query.call_args.args[0])
        self.assertIn("index_length", execute_query.call_args.args[0])
        self.assertEqual(rows[0]["table_rows"], 25)
        self.assertEqual(rows[0]["data_size_label"], "2.0 KiB")
        self.assertEqual(rows[0]["index_size_label"], "1.0 KiB")
        self.assertEqual(rows[0]["total_size_label"], "3.0 KiB")

    def test_export_log_limit_is_capped_at_two_thousand(self):
        with (
            patch.object(dashboard_queries, "execute_query", return_value=[
                {"Variable_name": "version", "Value": "9.7.4-cloud"},
                {"Variable_name": "version_with_update", "Value": "9.7.4.1-cloud"},
            ]) as execute_query,
            patch.object(dashboard_queries, "fetch_scalar", return_value="db-host"),
            patch.object(dashboard_queries, "fetch_dashboard_health_monitor", return_value={"available": False}),
            patch.object(dashboard_queries, "fetch_recent_error_log_rows", return_value=[]) as fetch_logs,
            patch.object(dashboard_queries, "empty_replication_overview_info", return_value={}),
            patch.object(dashboard_queries, "get_session_profile", return_value={"host": "db", "port": 3306}),
        ):
            overview = dashboard_queries.fetch_server_overview(
                recent_error_log_limit=5000,
                sections={"logs"},
            )

        self.assertEqual(overview["server_version"], "9.7.4.1-cloud")
        self.assertEqual(overview["server_base_version"], "9.7.4-cloud")
        execute_query.assert_called_once_with("SHOW GLOBAL VARIABLES LIKE %s", ["version%"])
        self.assertEqual(fetch_logs.call_args.kwargs["limit"], 2000)
        self.assertEqual(fetch_logs.call_args.kwargs["priorities"], [])

    def test_dashboard_falls_back_to_standard_server_version(self):
        with (
            patch.object(dashboard_queries, "execute_query", return_value=[
                {"Variable_name": "version", "Value": "8.4.8"},
            ]),
            patch.object(dashboard_queries, "fetch_scalar", return_value="db-host") as fetch_scalar,
            patch.object(dashboard_queries, "fetch_dashboard_health_monitor", return_value={"available": False}),
            patch.object(dashboard_queries, "fetch_recent_error_log_rows", return_value=[]),
            patch.object(dashboard_queries, "empty_replication_overview_info", return_value={}),
            patch.object(dashboard_queries, "get_session_profile", return_value={"host": "db", "port": 3306}),
        ):
            overview = dashboard_queries.fetch_server_overview(sections={"logs"})

        self.assertEqual(overview["server_version"], "8.4.8")
        self.assertEqual(overview["server_base_version"], "8.4.8")
        fetch_scalar.assert_called_once_with("SELECT @@hostname", default="-")

    def test_heatwave_patch_status_compares_installed_and_published_updates(self):
        self.addCleanup(heatwave_version_updates._heatwave_published_patches.cache_clear)
        with patch.object(heatwave_version_updates, "urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = (
                b"<p>HeatWave now includes the MySQL Critical Security Patch Updates (CSPUs) "
                b"26.10.0.1, <code>9.7.4.1</code>, and 8.4.13.1 in versions 26.10.0, 9.7.4, and ...</p>"
                b"<p>A separate announcement refers to 9.7.4.9.</p>"
            )
            for installed, expected in (
                ("9.7.4.0-cloud", "Update available — 9.7.4.1"),
                ("9.7.4.1-cloud", "No newer patch in OCI release notes"),
                ("9.7.4.10-cloud", "No newer patch in OCI release notes"),
                ("9.7.2.0-cloud", "Update availability unknown"),
                ("9.7.4-cloud", "Installed update level unavailable"),
                ("9.7.4.0", ""),
            ):
                with self.subTest(installed=installed):
                    self.assertEqual(heatwave_version_updates.heatwave_patch_status(installed), expected)
            urlopen.assert_called_once()

    def test_export_template_contract(self):
        root = Path(__file__).resolve().parents[1]
        Environment(loader=FileSystemLoader(root / "templates")).get_template("mysql_dashboard_export.html")
        source = (root / "templates" / "mysql_dashboard_export.html").read_text(encoding="utf-8")
        route_source = (root / "modules" / "dashboard_routes.py").read_text(encoding="utf-8")

        self.assertIn("DASHBOARD_EXPORT_ERROR_LOG_LIMIT = 2000", route_source)
        self.assertIn('data-report-section="global-variables"', source)
        self.assertIn('data-report-section="global-status"', source)
        self.assertIn('data-report-section="error-log"', source)
        self.assertNotIn('data-report-section="global-variables" open', source)
        self.assertIn("Exclude Note and System", source)
        self.assertIn('<option value="all">ALL</option>', source)
        self.assertIn("data-error-log-row", source)
        collapsed_sections = (
            "installed-components",
            "mysql-audit",
            "mysql-firewall",
            "password-policy",
            "replication-details",
            "db-inventory-details",
        )
        for section in collapsed_sections:
            self.assertIn(f'data-report-section="{section}"', source)
            self.assertNotIn(f'data-report-section="{section}" open', source)
        self.assertIn("<span>MySQL Audit</span>", source)
        self.assertIn("<h3>MySQL Audit Applied Users</h3>", source)
        self.assertIn("<span>MySQL Firewall</span>", source)
        self.assertIn("<span>Replication Details</span>", source)
        self.assertIn("<span>DB Inventory Details</span>", source)
        self.assertIn("<h3>Events</h3>", source)
        self.assertGreater(source.index("<h3>Events</h3>"), source.index("<h3>Stored Procedures / Functions</h3>"))

        parser = ReportSectionParser()
        parser.feed(source)
        self.assertEqual(
            parser.section_headings["mysql-audit"],
            ["MySQL Audit Variables and Status", "MySQL Audit Applied Users", "MySQL Audit Filters"],
        )
        self.assertEqual(
            parser.section_headings["mysql-firewall"],
            ["MySQL Firewall Variables and Status", "MySQL Firewall Users and Rules"],
        )
        self.assertEqual(
            parser.section_headings["replication-details"],
            [
                "Replica Status",
                "Replication Connection Status",
                "Replication Applier Coordinator",
                "Replication Applier Workers",
                "Group Replication Members",
                "Group Replication Member Stats",
            ],
        )
        self.assertEqual(
            parser.section_headings["db-inventory-details"],
            ["HeatWave Table Load", "InnoDB Tables", "Views", "Stored Procedures / Functions", "Events"],
        )

    def test_download_renders_front_page_data_and_health_details(self):
        root = Path(__file__).resolve().parents[1]
        app = Flask(__name__, template_folder=str(root / "templates"))
        app.testing = True
        health = {
            "available": True,
            "widgets": [{
                "label": "Host Memory Used", "percent": 65, "points": "36,58 348,53",
                "start": "12-23 13:00:00", "end": "12-23 13:01:00",
            }],
            "status": [{"name": "recovery_cycles", "value": 0}],
            "configuration": [{"name": "health_monitor.disk_running", "value": "ON"}],
            "reports": [{"label": "Disk Forecast Summary", "report": {"columns": ["STATUS"], "rows": [{"STATUS": "NORMAL"}]}}],
        }
        overview = {
            "server_hostname": "heatwave",
            "connection_endpoint": "mysql.example:3306",
            "server_version": "9.7.4.1-cloud",
            "server_base_version": "9.7.4-cloud",
            "server_usage": {
                "connections": 10, "max_connections": 40, "connections_percent": 25, "threads_running": 1,
                "uptime": "1d 1h 0m", "questions": 100, "bytes_received": "2.0 KiB", "bytes_sent": "3.0 KiB",
                "buffer_pool_data": "1.0 MiB", "buffer_pool_size": "4.0 MiB", "buffer_pool_percent": 25,
                "event_scheduler": "ON",
            },
            "schema_object_counts": {
                "larger_db": {"event_count": 3, "trigger_count": 1, "missing_primary_key_count": 1},
                "smaller_db": {"event_count": 4},
            },
            "inventory_details": [
                {"label": "Tables Without a Primary Key", "report": {"columns": ["Table"], "rows": [{"Table": "unkeyed_fixture"}]}},
                {"label": "Triggers", "report": {"columns": ["Trigger"], "rows": [{"Trigger": "trigger_fixture"}]}},
            ],
            "total_size_label": "3 KiB",
            "health_monitor": health,
            "host_usage": health["widgets"],
            "overview_alert_rows": [{"logged": "2026-12-23 13:00:00", "priority": "Error", "subsystem": "Server", "error_code": "MY-100001", "message": "<fixture warning>"}],
            "selected_error_log_period": {"label": "24 hours"},
            "recent_error_log_rows": [
                {"priority": "Note", "message": "Broader exported log"},
                {"priority": "Warning", "message": "Exported warning"},
                {"priority": "Error", "message": "Exported error"},
            ],
            "audit_info": dashboard_queries.empty_audit_security_info(),
            "firewall_info": dashboard_queries.empty_firewall_security_info(),
            "password_info": dashboard_queries.empty_password_security_info(),
            "replication_info": monitoring_queries.empty_replication_overview_info(),
        }

        def get_overview(**filters):
            self.assertEqual(filters["recent_error_log_limit"], 2000)
            self.assertEqual(filters["recent_error_log_priorities"], [])
            self.assertIn("health-monitor", filters["sections"])
            self.assertIn("inventory-details", filters["sections"])
            return overview

        inventory = [
            {"database_name": name, "is_system": False, "total_bytes": size, "db_size_label": label,
             "base_table_count": 2, "innodb_table_count": 1, "view_count": 1, "stored_procedure_count": 1, "function_count": 1}
            for name, size, label in (("smaller_db", 1024, "1 KiB"), ("larger_db", 2048, "2 KiB"))
        ]
        register_dashboard_routes(app, {
            "login_required": lambda route: route,
            "render_dashboard": lambda *args, **kwargs: "",
            "app_title": "DBConsole",
            "fetch_server_overview": get_overview,
            "fetch_database_inventory": lambda: inventory,
            "fetch_dashboard_heatwave_summary": lambda: {},
            "normalize_error_log_period": dashboard_queries.normalize_error_log_period,
            "normalize_error_log_code": lambda _: "",
            "normalize_error_log_message_like": lambda _: "",
            "fetch_all_show_variable_rows": lambda kind: (
                [{"name": "max_connections", "value": 40}, {"name": "event_scheduler", "value": "ON"}]
                if kind == "VARIABLES" else [{"name": "Threads_connected", "value": 10}, {"name": "Uptime", "value": 90000}]
            ),
            "fetch_db_admin_event_rows": lambda: [],
            "get_local_app_version": lambda: "1.0.0",
            "get_session_username": lambda: "operator",
            "fetch_setup_status": lambda: {"summary": "Ready"},
        })
        client = app.test_client()
        response = client.get("/mysql/dashboard/download")
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment; filename="admin-dashboard-', response.headers["Content-Disposition"])
        html = response.get_data(as_text=True)
        for value in (
            "DBConsole 1.0.0", "9.7.4.1-cloud", "9.7.4-cloud", "1.0 MiB / 4.0 MiB", "Scheduler on", "health_monitor.disk_running",
            "Disk Forecast Summary", "unkeyed_fixture", "trigger_fixture", "Broader exported log", "&lt;fixture warning&gt;",
            "<polyline", 'id="recent-alerts"', 'id="health-monitor"',
            'id="expand-report-sections"', 'id="collapse-report-sections"', 'id="inventory-search"', 'id="inventory-sort"',
            'data-name="larger_db" data-size="2048"', 'id="error-log-search"',
            'href="#global-variables"', 'href="#global-status"', 'id="global-variables-search"', 'id="global-status-search"',
            "<td>max_connections</td><td>40</td>", "<td>Threads_connected</td><td>10</td>",
        ):
            self.assertIn(value, html)
        self.assertLess(html.index('scope="row">larger_db'), html.index('scope="row">smaller_db'))
        self.assertNotIn("<fixture warning>", html)
        self.assertNotIn("<script src=", html)

        health["available"] = False
        overview["host_usage"] = []
        overview["overview_alert_rows"] = []
        overview["overview_alert_error"] = "Error log access denied"
        limited = client.get("/mysql/dashboard/download").get_data(as_text=True)
        self.assertNotIn('id="health-monitor"', limited)
        self.assertIn("Error log access denied", limited)

    def test_lakehouse_template_exposes_folder_population(self):
        root = Path(__file__).resolve().parents[1]
        Environment(loader=FileSystemLoader(root / "templates")).get_template("heatwave_external_lakehouse.html")
        source = (root / "templates" / "heatwave_external_lakehouse.html").read_text(encoding="utf-8")
        self.assertIn('name="populate_folders" value="1"', source)
        self.assertIn('params.set("populate_folders", "1")', source)


if __name__ == "__main__":
    unittest.main()
