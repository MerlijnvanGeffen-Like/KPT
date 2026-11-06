"""Regressies: dezelfde fouten mogen bij een nieuwe week niet terugkomen."""
from __future__ import annotations

import unittest
from datetime import date
from io import BytesIO

from pypdf import PdfReader

from kpt import storage
from kpt.storage import merge_file_catalog
from kpt.core import (
    _allocate_plan_km_by_country,
    _correct_french_km,
    _fill_incomplete_french_km,
    _assign_plan,
    _tunnel_label,
    _plan_index,
    _resolve_plan,
    build_customer_pdf,
    build_customer_pdf_rows,
    collapse_detail_summaries,
    dedupe_report_rows,
    dmy_iso,
    list_pdf_customers,
    parse_all_reports,
    parse_week_files,
)
from maak_pdf_per_klant import make_pdf_bytes


def trx(**kwargs):
    row = {
        "id": "",
        "date": "21/09/2026",
        "time": "10:00:00",
        "plate": "95BPS8",
        "plateRaw": "95-BPS-8",
        "km": 1.0,
        "eur": 1.0,
        "road": "",
        "entry": "",
        "exit": "",
        "tsp": "",
        "spec": "",
        "product": "",
        "country": "DE",
        "billing": "Billed",
    }
    row.update(kwargs)
    return row


class PipelineTests(unittest.TestCase):
    def test_tunnels_are_detected_without_becoming_a_country(self):
        lief = trx(country="BE", spec="Liefkenshoektunnel", entry="05600000 - LHT", km=0, eur=17.6)
        blank = trx(country="NL", spec="Blankenburg", product="Blankenburg", entry="RIGHT", km=0, eur=10.06)
        road = trx(country="BE", spec="Belgian toll roads", entry="Flanders Region - A13", km=20, eur=5.96)
        gantry = trx(
            country="NL",
            spec="Dutch toll roads",
            product="Toll",
            entry="A10 Coentunnel Noord",
            road="Vlaardingen",
            km=12,
            eur=2.4,
        )
        self.assertEqual(_tunnel_label(lief), "Liefkenshoek")
        self.assertEqual(_tunnel_label(blank), "Blankenburg")
        self.assertEqual(_tunnel_label(road), "")
        self.assertEqual(_tunnel_label(gantry), "")
        self.assertEqual(
            _tunnel_label(trx(country="NL", spec="Coentunnel", product="Toll", km=4, eur=4.92)),
            "",
        )
        self.assertEqual(
            _tunnel_label(trx(country="NL", spec="Beneluxtunnel", product="Heinenoordtunnel", km=0, eur=11.18)),
            "",
        )
        self.assertEqual(
            _tunnel_label(trx(country="NL", spec="Blankenburg", product="Blankenburg", km=168.6, eur=26.30)),
            "",
        )
        self.assertEqual(
            _tunnel_label(trx(country="NL", spec="Blankenburg", product="Blankenburg", km=4.2, eur=9.49)),
            "Blankenburg",
        )
        for spec, entry in (
            ("Dutch toll roads", "Heinenoord"),
            ("Dutch toll roads", "Beneluxtunnel"),
            ("Belgian toll roads", "Westerschelde"),
            ("French toll roads - TISPL", "SANEF"),
            ("German toll roads", "Sluiskil"),
        ):
            self.assertEqual(
                _tunnel_label(trx(spec=spec, product="Toll", entry=entry, road=entry, km=10, eur=3)),
                "",
            )

    def test_vos_keeps_only_the_real_tunnel_fee(self):
        """Poortnamen blijven tol. Alleen Blankenburg is de tunnel van 01-BZR-1."""
        import openpyxl

        workbook = openpyxl.Workbook()
        vos = workbook.active
        vos.title = "02-10-2026"
        vos.append(["Klant", "Auto", "Rit", "Omschrijving", "", "Km", "Kenteken"])
        vos.append(["Vos", "1", "1", "Krefeld Venlo Poeldijk", "", 535, "01-BZR-1"])
        erp = workbook.create_sheet("29-09-2026")
        erp.append(["Klant", "Auto", "Rit", "Omschrijving", "", "Km", "Kenteken"])
        erp.append(["J. van Erp", "1", "1", "Tilburg-Naaldwijk-Genderen", "", 420, "67-BPL-1"])
        buffer = BytesIO()
        workbook.save(buffer)
        header = (
            "Trx ID;Trx Date;Truck PlateNr;Trx Country;Distance KM;Total Amt (EUR);"
            "Billing Status;Road Name;Entry Terminal;Spec Page;Prod Descr;Trx Amt (EUR)"
        )
        report = "\n".join(
            [
                header,
                "1;02/10/2026;01-BZR-1;DE;82.1;28.55;Billed;;Krefeld;German toll roads;Toll",
                "2;02/10/2026;01-BZR-1;NL;201.0;31.34;Billed;;A73;Dutch toll roads;Toll",
                "3;02/10/2026;01-BZR-1;NL;12.0;10.00;Billed;Vlaardingen;A10 Coentunnel Noord;Dutch toll roads;Toll",
                "4;02/10/2026;01-BZR-1;NL;8.0;8.50;Billed;;Beneluxtunnel;Dutch toll roads;Toll",
                "5;02/10/2026;01-BZR-1;NL;6.0;7.80;Billed;;Heinenoordtunnel;Dutch toll roads;Toll",
                "6;02/10/2026;01-BZR-1;NL;0;10.06;Billed;;RIGHT;Blankenburg;Blankenburg;9.49",
                "7;29/09/2026;67-BPL-1;NL;40.0;4.92;Billed;;Coentunnel;Dutch toll roads;Toll",
                "8;29/09/2026;67-BPL-1;NL;20.0;11.18;Billed;;Beneluxtunnel;Coentunnel;Toll",
                "9;29/09/2026;67-BPL-1;NL;30.0;31.99;Billed;Vlaardingen;Heinenoord;Dutch toll roads;Toll",
            ]
        )
        uploaded = {
            "Week 40-2026.xlsx": {"data": buffer.getvalue(), "mtime": 1, "kind": "planning"},
            "report.csv": {"data": report.encode(), "mtime": 2, "kind": "report"},
        }
        _meta, by_customer = build_customer_pdf_rows("Week 40-2026", uploaded)
        vos_nl = next(row for row in by_customer["Vos"] if row["country"] == "Nederland")
        self.assertAlmostEqual(vos_nl["eur"], 57.64)
        self.assertAlmostEqual(vos_nl["tunnelEur"], 9.49)
        erp_nl = by_customer["J. van Erp"][0]
        self.assertAlmostEqual(erp_nl["eur"], 48.09)
        self.assertAlmostEqual(erp_nl["tunnelEur"], 0.0)

    def test_liefkenshoek_invoice_uses_net_toll_not_telepass_gross(self):
        """Tunnels zijn exclusief btw. Liefkenshoek wordt 14,55, Blankenburg blijft 9,49."""
        import openpyxl

        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "06-07-2026"
        sheet.append(["Klant", "Auto", "Rit", "Omschrijving", "", "Km", "Kenteken"])
        sheet.append(["Van der Werff", "1", "1", "Antwerpen", "", 400, "43-BRT-3"])
        buffer = BytesIO()
        workbook.save(buffer)
        header = (
            "Trx ID;Trx Date;Truck PlateNr;Trx Country;Distance KM;Total Amt (EUR);"
            "Billing Status;Entry Terminal;Spec Page;Prod Descr;Trx Amt (EUR);Trx Amt Nett (EUR)"
        )
        report = "\n".join(
            [
                header,
                "1;06/07/2026;43-BRT-3;BE;0;17.60;Billed;05600000 - LHT;Liefkenshoektunnel;Toll;17.60;14.55",
                "2;06/07/2026;43-BRT-3;BE;0;0.04;Billed;Multi Service;Liefkenshoektunnel;VAT Correction;0.04;0",
                "3;06/07/2026;43-BRT-3;BE;20;5.96;Billed;Flanders Region - A13;Belgian toll roads;Toll;5.96;5.96",
                "4;06/07/2026;43-BRT-3;NL;0;10.06;Billed;;RIGHT;Blankenburg;Blankenburg;9.49;9.49",
            ]
        )
        slim = "\n".join(
            [
                "Trx ID;Trx Date;Truck PlateNr;Trx Country;Distance KM;Total Amt (EUR);"
                "Billing Status;Entry Terminal;Spec Page;Prod Descr;Trx Amt (EUR)",
                "9;06/07/2026;43-BRT-3;BE;0;17.60;Billed;05600000 - LHT;Liefkenshoektunnel;Toll;17.60",
            ]
        )
        uploaded = {
            "Week 28-2026.xlsx": {"data": buffer.getvalue(), "mtime": 1, "kind": "planning"},
            "report.csv": {"data": report.encode(), "mtime": 2, "kind": "report"},
        }
        _meta, by_customer = build_customer_pdf_rows("Week 28-2026", uploaded)
        rows = by_customer["Van der Werff"]
        belgium = next(row for row in rows if row["country"] == "België")
        holland = next(row for row in rows if row["country"] == "Nederland")
        self.assertAlmostEqual(belgium["tunnelEur"], 14.55)
        self.assertAlmostEqual(belgium["eur"], 5.96)
        self.assertAlmostEqual(holland["tunnelEur"], 9.49)
        self.assertAlmostEqual(holland["eur"], 0.0)

        uploaded["report.csv"] = {"data": slim.encode(), "mtime": 3, "kind": "report"}
        _meta, by_customer = build_customer_pdf_rows("Week 28-2026", uploaded)
        self.assertAlmostEqual(by_customer["Van der Werff"][0]["tunnelEur"], 14.55)

    def test_local_login_session_is_remembered(self):
        session_id = "test-local-login"
        storage._MEMORY_SESSIONS.pop(session_id, None)
        original = storage.get_store
        storage.get_store = lambda: None
        try:
            storage.save_session(
                session_id,
                {"files": {}, "state": {}, "user": "beheer", "admin": True},
            )
            loaded = storage.load_session(session_id)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["user"], "beheer")
        finally:
            storage.get_store = original
            storage._MEMORY_SESSIONS.pop(session_id, None)

    def test_session_keeps_other_week_files(self):
        previous = {
            "Week 39-2026.xls": {"mtime": 1, "kind": "planning", "size": 10},
            "rapport.csv": {"mtime": 2, "kind": "report", "size": 20},
        }
        incoming = {
            "rapport.csv": {"data": b"csv", "mtime": 2, "kind": "report", "size": 20},
            "Week 40-2026.xls": {"data": b"xls", "mtime": 3, "kind": "planning"},
        }
        catalog = merge_file_catalog(previous, incoming, loaded_kinds={"report"})
        self.assertEqual(
            set(catalog),
            {"Week 39-2026.xls", "Week 40-2026.xls", "rapport.csv"},
        )
        only_new_week = merge_file_catalog(
            {"Week 39-2026.xls": {"mtime": 1, "kind": "planning", "size": 10}},
            {"Week 40-2026.xls": {"data": b"xls", "mtime": 3, "kind": "planning"}},
            loaded_kinds={"report"},
        )
        self.assertEqual(set(only_new_week), {"Week 39-2026.xls", "Week 40-2026.xls"})

    def test_parse_all_reports_keeps_every_file(self):
        header = "Trx ID;Trx Date;Truck PlateNr;Trx Country;Distance KM;Total Amt (EUR);Billing Status"
        uploaded = {
            "week39.csv": {
                "data": f"{header}\n1;21/09/2026;11-AAA-1;NL;10;5.00;Billed\n".encode(),
                "mtime": 1,
                "kind": "report",
            },
            "week40.csv": {
                "data": f"{header}\n2;28/09/2026;22-BBB-2;BE;8;3.50;Billed\n".encode(),
                "mtime": 2,
                "kind": "report",
            },
        }
        rows, names = parse_all_reports(uploaded)
        self.assertEqual(sorted(names), ["week39.csv", "week40.csv"])
        self.assertEqual({row["plate"] for row in rows}, {"11AAA1", "22BBB2"})
        self.assertAlmostEqual(sum(row["eur"] for row in rows), 8.5)

    def test_dmy_iso_accepts_separators(self):
        self.assertEqual(dmy_iso("22/09/2026"), "2026-09-22")
        self.assertEqual(dmy_iso("22-09-2026"), "2026-09-22")
        self.assertEqual(dmy_iso("2026-09-22"), "2026-09-22")
        self.assertEqual(dmy_iso("22.09.2026 14:36:43"), "2026-09-22")
    def test_dedupe_prefers_billed_over_dont_bill(self):
        rows = dedupe_report_rows(
            [
                trx(id="a1", billing="Don't Bill", eur=12.01, km=20),
                trx(id="b2", billing="Billed", eur=12.01, km=20),
            ]
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["billing"], "Billed")
        self.assertEqual(rows[0]["eur"], 12.01)

    def test_german_summary_and_foreign_bundle_dropped(self):
        gantries = [
            trx(id=str(i), time=f"10:0{i}:00", road=f"A {i}", entry=f"A {i}", km=10, eur=2)
            for i in range(6)
        ]
        summary = trx(id="sum", time="10:09:00", entry="123456", km=60, eur=12)
        foreign = trx(id="at", time="10:10:00", entry="ASFINAG", km=320, eur=80, country="DE")
        sanef = trx(id="fr", time="11:00:00", entry="SANEF - PONT STE MAXENCE", km=40, eur=171.85, country="DE")
        spain = trx(id="es", time="11:10:00", entry="IBERPISTAS - MIRANDA", km=20, eur=40, country="DE")
        portugal = trx(id="pt", time="11:20:00", entry="BRISA - CAMPO", km=20, eur=30, country="PT")
        kept = collapse_detail_summaries(gantries + [summary, foreign, sanef, spain, portugal])
        ids = {row["id"] for row in kept}
        self.assertTrue({"0", "1", "2", "3", "4", "5"} <= ids)
        self.assertNotIn("sum", ids)
        self.assertNotIn("es", ids)
        self.assertNotIn("pt", ids)
        self.assertIn("at", ids)
        self.assertIn("fr", ids)
        by_id = {row["id"]: row for row in kept}
        self.assertEqual(by_id["at"]["country"], "DE")
        self.assertEqual(by_id["fr"]["country"], "DE")
        self.assertAlmostEqual(sum(row["eur"] for row in kept if row["country"] == "DE"), 12.0 + 80 + 171.85)

    def test_french_toll_is_billed_to_the_customer(self):
        import openpyxl

        workbook = openpyxl.Workbook()
        first = workbook.active
        first.title = "21-09-2026"
        second = workbook.create_sheet("22-09-2026")
        for sheet, desc in (
            (first, "Moerdijk GuillerVille"),
            (second, "Guiller Ville Ploermel"),
        ):
            sheet.append(["Klant", "Auto", "Rit", "Omschrijving", "", "Km", "Kenteken"])
            sheet.append(["ETC", "1", "12", desc, "", 610, "42-BXP-8"])
        buffer = BytesIO()
        workbook.save(buffer)
        header = (
            "Trx ID;Trx Date;Truck PlateNr;Trx Country;Distance KM;Total Amt (EUR);"
            "Billing Status;Entry Terminal;Spec Page"
        )
        report = "\n".join(
            [
                header,
                "1;21/09/2026;42-BXP-8;NL;127.5;19.89;Billed;Telepass Netherlands;Dutch toll roads",
                "2;21/09/2026;42-BXP-8;FR;17.5;51.90;Billed;SANEF - DOURGES;French toll roads - TISPL",
                "3;22/09/2026;42-BXP-8;FR;12.7;59.72;Billed;SAPN - COTTEVRARD;French toll roads - TISPL",
                "4;23/09/2026;42-BXP-8;FR;34.3;188.30;Billed;ALIS - A28;French toll roads - TISPL",
            ]
        )
        uploaded = {
            "Week 39-2026.xlsx": {"data": buffer.getvalue(), "mtime": 1, "kind": "planning"},
            "report.csv": {"data": report.encode(), "mtime": 2, "kind": "report"},
        }
        customers = list_pdf_customers("Week 39-2026", uploaded)
        etc = next(item for item in customers["customers"] if item["customer"] == "ETC")
        self.assertIn("Frankrijk", etc["countries"])
        self.assertAlmostEqual(etc["eur"], 19.89 + 51.90 + 59.72)
        pdf = build_customer_pdf("Week 39-2026", "ETC", "", uploaded)
        text = "".join(page.extract_text() or "" for page in PdfReader(BytesIO(pdf)).pages)
        self.assertIn("Frankrijk", text)
        self.assertIn("51,90", text)
        self.assertIn("59,72", text)
        self.assertNotIn("188,30", text)

    def test_report_km_is_not_rewritten(self):
        self.assertEqual(_correct_french_km(12.45, 18.83, "FR"), 12.45)
        self.assertEqual(_correct_french_km(124.5, 18.83, "FR"), 124.5)

    def test_plan_km_is_per_country_not_trip_total(self):
        rows = [
            {"date": date(2026, 9, 23), "plate": "X", "customer": "ETC", "country": "België", "km": 40.0, "planKm": 760.0},
            {"date": date(2026, 9, 23), "plate": "X", "customer": "ETC", "country": "Frankrijk", "km": 343.2, "planKm": 760.0},
            {"date": date(2026, 9, 23), "plate": "X", "customer": "ETC", "country": "Nederland", "km": 20.0, "planKm": 760.0},
        ]
        _allocate_plan_km_by_country(rows)
        by_country = {row["country"]: row["planKm"] for row in rows}
        self.assertEqual(by_country["België"], 40.0)
        self.assertEqual(by_country["Nederland"], 20.0)
        self.assertEqual(by_country["Frankrijk"], 700.0)
        self.assertEqual(sum(by_country.values()), 760.0)

    def test_same_week_file_twice_does_not_double_km(self):
        import openpyxl

        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "02-10-2026"
        sheet.append(["Klant", "Auto", "Rit", "Omschrijving", "", "Km", "Kenteken"])
        sheet.append(["Vos", "1", "1", "Krefeld Venlo Poeldijk", "", 535, "01-BZR-1"])
        buffer = BytesIO()
        workbook.save(buffer)
        data = buffer.getvalue()
        uploaded = {
            "Week 40-2026.xlsx": {"data": data, "mtime": 1, "kind": "planning"},
            "Week 40-2026 (1).xlsx": {"data": data, "mtime": 2, "kind": "planning"},
        }
        rows = parse_week_files(uploaded)["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["km"], 535)

    def test_toll_is_assigned_to_only_one_week(self):
        def plan(week, day, ritnr):
            return {
                "week": week,
                "date": day,
                "plate": "X",
                "customer": "TNT",
                "km": 100,
                "tripNumber": ritnr,
                "plateRaw": "X",
            }

        index = _plan_index(
            [
                plan("Week 36-2026", "2026-09-01", "36a"),
                plan("Week 36-2026", "2026-09-04", "36b"),
                plan("Week 36-2026", "2026-09-06", "36c"),
                plan("Week 37-2026", "2026-09-03", "37a"),
                plan("Week 37-2026", "2026-09-07", "37b"),
                plan("Week 37-2026", "2026-09-08", "37c"),
            ]
        )
        plan36, exact36 = _assign_plan("2026-09-04", "X", index)
        self.assertTrue(exact36)
        self.assertEqual(plan36["week"], "Week 36-2026")
        plan37, exact37 = _assign_plan("2026-09-07", "X", index)
        self.assertTrue(exact37)
        self.assertEqual(plan37["week"], "Week 37-2026")
        missing, missing_exact = _assign_plan("2026-09-05", "X", index)
        self.assertIsNone(missing)
        self.assertFalse(missing_exact)

    def test_plate_on_another_day_is_not_billed(self):
        plan = {"date": "2026-09-28", "plate": "53BTK5", "customer": "Verhoeven", "km": 400, "tripNumber": "1"}
        found, exact = _resolve_plan(
            "2026-09-28",
            "53BTK5",
            {("2026-09-28", "53BTK5"): plan},
            {"53BTK5": [plan]},
            "2026-09-28",
            "2026-10-03",
        )
        self.assertIs(found, plan)
        self.assertTrue(exact)
        dealer, _ = _resolve_plan(
            "2026-09-28",
            "53BTK5",
            {("2026-09-29", "53BTK5"): plan},
            {"53BTK5": [plan]},
            "2026-09-28",
            "2026-10-03",
        )
        self.assertIsNone(dealer)

    def test_incomplete_french_km_filled_from_rittenboek(self):
        rows = [
            {"country": "Frankrijk", "planKm": 700.0, "km": 343.2, "eur": 188.3},
        ]
        _fill_incomplete_french_km(rows)
        self.assertTrue(rows[0]["kmFromPlan"])
        self.assertEqual(rows[0]["km"], 700.0)
        self.assertEqual(rows[0]["kmReport"], 343.2)
        self.assertEqual(rows[0]["eur"], 188.3)
        partial = [{"country": "Frankrijk", "planKm": 313.1, "km": 175.4, "eur": 51.9}]
        _fill_incomplete_french_km(partial)
        self.assertEqual(partial[0]["km"], 313.1)
        self.assertEqual(partial[0]["eur"], 51.9)

    def test_customer_pdf_has_read_guide_not_internal_notes(self):
        pdf = make_pdf_bytes(
            "ETC",
            [
                {
                    "date": date(2026, 9, 23),
                    "plate": "00-ABC-1",
                    "ritnr": "12",
                    "weg": "Perwez",
                    "country": "Frankrijk",
                    "planKm": 700.0,
                    "km": 700.0,
                    "kmFromPlan": True,
                    "eur": 188.3,
                }
            ],
            {"id": "Week 39-2026", "from": "2026-09-21", "to": "2026-09-27", "date": ""},
            "Wekelijks_rapport_geheim.csv",
        )
        text = "".join(page.extract_text() or "" for page in PdfReader(BytesIO(pdf)).pages)
        self.assertIn("Leeswijzer", text)
        self.assertIn("KM rit", text)
        self.assertIn("12", text)
        self.assertNotIn("Perwez", text)
        self.assertNotIn("Weg", text)
        self.assertIn("planning", text.lower())
        self.assertIn("rittenboek", text.lower())
        self.assertNotIn("Don't Bill", text)
        self.assertNotIn("Gefactureerd", text)
        self.assertNotIn("Wekelijks_rapport_geheim.csv", text)
        self.assertNotIn("TISPL", text)
        self.assertNotIn("Telepass", text)
        self.assertNotIn("Tunnel €", text)

    def test_customer_pdf_puts_tunnel_on_same_row(self):
        pdf = make_pdf_bytes(
            "Van der Werff",
            [
                {
                    "date": date(2026, 8, 14),
                    "plate": "BB-317-Z",
                    "ritnr": "1",
                    "country": "België",
                    "planKm": 400.0,
                    "km": 120.0,
                    "eur": 48.21,
                    "tunnel": "Liefkenshoek",
                    "tunnelEur": 14.55,
                }
            ],
            {"id": "Week 33-2026", "from": "2026-08-10", "to": "2026-08-15", "date": ""},
            "rapport.csv",
        )
        text = "".join(page.extract_text() or "" for page in PdfReader(BytesIO(pdf)).pages)
        self.assertIn("België", text)
        self.assertNotIn("Liefkenshoek", text)
        self.assertIn("Tunnel €", text)
        self.assertIn("14,55", text)
        self.assertIn("48,21", text)


if __name__ == "__main__":
    unittest.main()
