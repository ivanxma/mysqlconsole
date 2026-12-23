import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from jinja2 import Environment, FileSystemLoader

from modules import dashboard_queries, heatwave_version_updates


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
            if section:
                self.section_headings[section].append("".join(parts).strip())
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
            ["Database Inventory", "InnoDB Tables", "Views", "Stored Procedures / Functions", "Events"],
        )

    def test_lakehouse_template_exposes_folder_population(self):
        root = Path(__file__).resolve().parents[1]
        Environment(loader=FileSystemLoader(root / "templates")).get_template("heatwave_external_lakehouse.html")
        source = (root / "templates" / "heatwave_external_lakehouse.html").read_text(encoding="utf-8")
        self.assertIn('name="populate_folders" value="1"', source)
        self.assertIn('params.set("populate_folders", "1")', source)


if __name__ == "__main__":
    unittest.main()
