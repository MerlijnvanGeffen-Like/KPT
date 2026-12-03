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

    def test_unmatched_toll_gets_its_own_pdf(self):
        """Tol zonder rit die dag mag niet verdwijnen: aparte PDF 'Niet toegewezen tol'."""
        import io
        import zipfile

        import openpyxl

        from kpt.core import _week_pdf_rows, build_customer_zip, build_unmatched_pdf

        workbook = openpyxl.Workbook()
        day = workbook.active
        day.title = "26-10-2026"
        day.append(["Klant", "Auto", "Rit", "Omschrijving", "", "Km", "Kenteken"])
        day.append(["ETC", "1", "1", "Rotterdam-Oss", "", 276, "53-BTK-5"])
        buffer = BytesIO()
        workbook.save(buffer)
        report = "\n".join(
            [
                "Trx ID;Trx Date;Truck PlateNr;Trx Country;Distance KM;Total Amt (EUR);Billing Status;Entry Terminal",
                "1;26/10/2026;53-BTK-5;NL;200.0;31.20;Billed;A15",
                "2;27/10/2026;53BTK5;NL;307.0;47.88;Billed;A16",
                "3;26/10/2026;38-BNT-1;NL;25.1;3.14;Billed;A2",
                "4;30/10/2026;99-ZZZ-9;NL;50.0;9.00;Billed;A2",
                "5;02/11/2026;99-ZZZ-9;NL;50.0;7.00;Billed;A2",
            ]
        )
        uploaded = {
            "Week 44-2026.xlsx": {"data": buffer.getvalue(), "mtime": 1, "kind": "planning"},
            "report.csv": {"data": report.encode(), "mtime": 2, "kind": "report"},
        }
        meta, by_customer, unmatched = _week_pdf_rows("Week 44-2026", uploaded)
        self.assertAlmostEqual(sum(row["eur"] for row in by_customer["ETC"]), 31.20)
        # Hele kalenderweek telt mee, ook 27/10 en 30/10 zonder rittenboekblad; 02/11 niet.
        self.assertEqual([row["plate"] for row in unmatched], ["38-BNT-1", "53-BTK-5", "99-ZZZ-9"])
        self.assertAlmostEqual(meta["unmatchedTollEur"], 3.14 + 47.88 + 9.00)
        self.assertIn("niet in het rittenboek", unmatched[0]["ritnr"])
        self.assertIn("wel op 26-10", unmatched[1]["ritnr"])

        text = "".join(page.extract_text() for page in PdfReader(BytesIO(build_unmatched_pdf("Week 44-2026", uploaded))).pages)
        self.assertIn("Niet toegewezen tol", text)
        self.assertIn("38-BNT-1", text)
        self.assertIn("3,14", text)

        names = zipfile.ZipFile(io.BytesIO(build_customer_zip("Week 44-2026", uploaded))).namelist()
        self.assertIn("Week 44-2026/Niet toegewezen tol - Week 44-2026.pdf", names)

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

    def test_telepass_trip_summary_spanning_two_days_is_not_counted(self):
        # 42-BXP-8, 27-10-2026: de somregel (start 26-10, eind 27-10) heeft een
        # tekst als begin-tolpunt en kwam bovenop de deeltrajecten. Factuur: alleen deeltrajecten.
        day1 = [
            trx(id=f"d{i}", date="26/10/2026", time=f"14:0{i}:00", entry=f"A4 - Punt {i}",
                km=10, eur=3.48, supplId=f"500000187204124-15009163{i:02d}")
            for i in range(3)
        ]
        day2 = [
            trx(id=f"e{i}", date="27/10/2026", time=f"03:1{i}:00", entry=f"A6 - Punt {i}",
                km=5, eur=1.74, supplId=f"500000187204124-15009164{i:02d}")
            for i in range(3)
        ]
        summary = trx(id="sum", date="27/10/2026", time="06:56:18", entry="APRR - BERSAILLIN",
                      exit="000294502", km=45, eur=15.66, supplId="500000187204124-500000187204124")
        lone_summary = trx(id="lone", date="27/10/2026", time="20:00:00", entry="000260460",
                           km=30, eur=10.44, supplId="500000199999999-500000199999999")
        kept = collapse_detail_summaries(day1 + day2 + [summary, lone_summary])
        ids = {row["id"] for row in kept}
        self.assertNotIn("sum", ids)
        self.assertIn("lone", ids)  # geen deeltrajecten geüpload: somregel blijft
        on_27 = [row for row in kept if row["date"] == "27/10/2026"]
        self.assertAlmostEqual(sum(row["eur"] for row in on_27), 3 * 1.74 + 10.44)
        self.assertAlmostEqual(sum(row["km"] for row in on_27), 15 + 30)

    def test_trip_summary_dropped_without_suppl_trx_id(self):
        # BD-248-D, week 47: het website-CSV had geen Suppl Trx ID; de somregel
        # kwam bovenop de deeltrajecten (702,4 km i.p.v. 452,3 km).
        day1 = [
            trx(id=f"a{i}", date="17/11/2026", time=f"22:0{i}:00", entry=f"A7 - Punt {i} - Punt {i + 1}",
                km=10.0, eur=3.48)
            for i in range(3)
        ]
        day2 = [
            trx(id=f"b{i}", date="18/11/2026", time=f"05:1{i}:00", entry=f"B6 - Punt {i} - Punt {i + 1}",
                km=5.0, eur=1.74)
            for i in range(2)
        ]
        summary = trx(id="sum", date="18/11/2026", time="05:30:00", entry="000294502",
                      exit="000301145", km=40.0, eur=13.92)
        later = [trx(id="c0", date="18/11/2026", time="09:00:00", entry="A2 - X - Y", km=7.0, eur=2.44)]
        loose = trx(id="loose", date="18/11/2026", time="12:00:00", entry="Herrentunnel", km=1.0, eur=9.0)
        kept = collapse_detail_summaries(day1 + day2 + [summary] + later + [loose])
        ids = {row["id"] for row in kept}
        self.assertNotIn("sum", ids)
        self.assertIn("loose", ids)  # sluit niet aan op deeltrajecten: blijft staan
        self.assertTrue({"a0", "a1", "a2", "b0", "b1", "c0"} <= ids)
        on_18 = [row for row in kept if row["date"] == "18/11/2026"]
        self.assertAlmostEqual(sum(row["km"] for row in on_18), 10.0 + 7.0 + 1.0)

    def test_more_toll_km_than_trip_km_is_flagged(self):
        """Tol-km boven de rit-km kan niet: de week krijgt een rode melding, de klant 'Controleren'."""
        import openpyxl

        from kpt.core import _week_pdf_rows

        workbook = openpyxl.Workbook()
        day = workbook.active
        day.title = "18-11-2026"
        day.append(["Klant", "Auto", "Rit", "Omschrijving", "", "Km", "Kenteken"])
        day.append(["Vos", "1", "1", "Hildesheim-Stendal", "", 480, "BD-248-D"])
        day.append(["Vos", "2", "2", "Essen-Datteln-Venlo-Zaltb.", "", 438, "77-BLK-2"])
        buffer = BytesIO()
        workbook.save(buffer)
        report = "\n".join(
            [
                "Trx ID;Trx Date;Trx Time;Truck PlateNr;Trx Country;Distance KM;Total Amt (EUR);Billing Status;Entry Terminal",
                "1;18/11/2026;08:00:00;BD-248-D;DE;452.3;157.26;Billed;A7 - Hildesheim - Hannover",
                "2;18/11/2026;09:00:00;BD-248-D;NL;250.1;39.00;Billed;A1",
                "3;18/11/2026;10:00:00;77-BLK-2;DE;214.3;74.48;Billed;A3 - Essen - Datteln",
                "4;18/11/2026;11:00:00;77-BLK-2;NL;198.1;30.89;Billed;A73",
            ]
        )
        uploaded = {
            "Week 47-2026.xlsx": {"data": buffer.getvalue(), "mtime": 1, "kind": "planning"},
            "report.csv": {"data": report.encode(), "mtime": 2, "kind": "report"},
        }
        meta, by_customer, _ = _week_pdf_rows("Week 47-2026", uploaded)
        self.assertEqual(
            meta["kmChecks"],
            [{"date": "2026-11-18", "plate": "BD-248-D", "customer": "Vos", "tollKm": 702.4, "planKm": 480.0}],
        )
        error = [note for note in meta["qualityNotes"] if note["level"] == "error"]
        self.assertEqual(len(error), 1)
        self.assertIn("18-11-2026 BD-248-D (Vos): 702,4 km tol, 480,0 km gereden", error[0]["text"])
        flagged = {row["plate"] for row in by_customer["Vos"] if row.get("kmCheck")}
        self.assertEqual(flagged, {"BD-248-D"})  # 77-BLK-2: 412,4 km tol < 438 km
        vos = list_pdf_customers("Week 47-2026", uploaded)["customers"][0]
        self.assertEqual(vos["kmWarnings"], 1)

    def test_trip_running_into_next_day_is_explained_not_flagged(self):
        """BB-318-Z week 47: 's avonds op 19-11 al naar Heerenveen voor de rit van 20-11."""
        import openpyxl

        from kpt.core import _week_pdf_rows

        workbook = openpyxl.Workbook()
        first = workbook.active
        first.title = "19-11-2026"
        first.append(["Klant", "Auto", "Rit", "Omschrijving", "", "Km", "Kenteken"])
        first.append(["U&B", "1", "153058", "Winterswijk-Uden-B&D", "", 262, "BB-318-Z"])
        first.append(["U&B", "2", "153059", "Oss", "", 100, "99-BSF-4"])
        second = workbook.create_sheet("20-11-2026")
        second.append(["Klant", "Auto", "Rit", "Omschrijving", "", "Km", "Kenteken"])
        second.append(["U&B", "1", "153189", "Heerenveen-Uden-B&D", "", 231, "BB-318-Z"])
        second.append(["Vos", "2", "9", "Krefeld", "", 50, "99-BSF-4"])
        buffer = BytesIO()
        workbook.save(buffer)
        report = "\n".join(
            [
                "Trx ID;Trx Date;Trx Time;Truck PlateNr;Trx Country;Distance KM;Total Amt (EUR);Billing Status;Entry Terminal",
                "1;19/11/2026;10:00:00;BB-318-Z;DE;58.6;20.36;Billed;A57 - Goch - Kleve",
                "2;19/11/2026;12:00:00;BB-318-Z;NL;47.2;7.36;Billed;Gennep",
                "3;19/11/2026;18:28:15;BB-318-Z;NL;194.0;30.26;Billed;Veghel-Heerenveen",
                "4;20/11/2026;10:55:58;BB-318-Z;NL;185.2;28.89;Billed;Heerenveen",
                # 99-BSF-4: andere klant de volgende dag, dus wel een echte melding.
                "5;19/11/2026;09:00:00;99-BSF-4;NL;120.0;18.72;Billed;A59",
                "6;20/11/2026;09:00:00;99-BSF-4;NL;10.0;1.56;Billed;A59",
            ]
        )
        uploaded = {
            "Week 47-2026.xlsx": {"data": buffer.getvalue(), "mtime": 1, "kind": "planning"},
            "report.csv": {"data": report.encode(), "mtime": 2, "kind": "report"},
        }
        meta, by_customer, _ = _week_pdf_rows("Week 47-2026", uploaded)
        self.assertEqual([item["plate"] for item in meta["kmSpillover"]], ["BB-318-Z"])
        self.assertEqual(meta["kmSpillover"][0]["bothTollKm"], 485.0)
        self.assertEqual(meta["kmSpillover"][0]["bothPlanKm"], 493.0)
        self.assertEqual([item["plate"] for item in meta["kmChecks"]], ["99-BSF-4"])
        info = [note["text"] for note in meta["qualityNotes"] if note["level"] == "info"]
        self.assertTrue(any("In orde: BB-318-Z (U&B)" in text and "geen actie nodig" in text for text in info))
        self.assertFalse(any(row.get("kmCheck") for row in by_customer["U&B"] if row["plate"] == "BB-318-Z"))

    def test_customer_name_with_ampersand_is_printed_as_is(self):
        # Week 47: "Klant: U&B;" stond op de PDF; de & werd als opmaakcode gelezen.
        rows = [
            {
                "date": date(2026, 11, 19),
                "plate": "BB-318-Z",
                "ritnr": "153058 / G&L <retour>",
                "country": "Nederland",
                "planKm": 262.0,
                "km": 241.2,
                "eur": 37.62,
            }
        ]
        meta = {"id": "Week 47-2026", "from": "2026-11-16", "to": "2026-11-21"}
        text = PdfReader(BytesIO(make_pdf_bytes("U&B", rows, meta, "test"))).pages[0].extract_text()
        self.assertIn("Klant: U&B\n", text + "\n")
        self.assertNotIn("U&B;", text)
        self.assertIn("G&L <retour>", text)

    def test_website_csv_keeps_suppl_trx_id_column(self):
        from pathlib import Path

        script = (Path(__file__).resolve().parent.parent / "public" / "app.js").read_text(encoding="utf-8")
        start = script.index("const SLIM_COLUMNS")
        block = script[start:script.index("];", start)]
        self.assertIn('"Suppl Trx ID"', block)

    def test_same_second_segments_on_different_roads_both_count(self):
        rows = dedupe_report_rows(
            [
                trx(id="p", time="12:00:27", entry="B1 - Plockstrasse", km=0.3, eur=0.1, supplId="5-1"),
                trx(id="q", time="12:00:27", entry="B1 - Erftstrasse", km=0.3, eur=0.1, supplId="5-2"),
            ]
        )
        self.assertEqual(len(rows), 2)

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
