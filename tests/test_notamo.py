"""Flying with Notamo: the closures in the OFP's NOTAMs, read for ATC and the copilot."""

from localtc import notamo


def test_taxiways_and_stands_closed_are_read():
    notices, stands, partial = notamo.closures(
        "CLSD MANOEUVERING AREA DUE TO WIP: - TWY LINK A2, TWY LINK A3 AND TWY LINK G CLSD. - TWY A FROM PS 6 TO TWY "
        "LINK A3 CLSD.")
    assert [s for _, s, _ in notices] == ["A2", "A3", "G"] and partial == ["A"]  # (not all of A)
    assert notamo.closures("ACFT STANDS 401 402 AND 404 CLOSED DUE TO WIP")[1] == ["401", "402", "404"]
    assert notamo.closures("CLSD PARKING STANDS DUE TO WIP: S1,S2 E1 6,7B THE CLSD PRKG STANDS")[1] == \
        ["S1", "S2", "E1", "6", "7B"]
    assert notamo.closures("HLP WEST STAND 1 CLSD DUE TO WIP.")[1] == []


def test_runways_segments_and_restrictions():
    assert notamo.closures("RWY 16/34 CLSD")[0] == [("runway_closed", "16/34", "")]
    assert notamo.closures("TWY N CLSD BTN TWY Z AND TWY M2")[0] == [("taxiway_closed", "N", "Z/M2")]
    assert notamo.closures("TWY J CLSD FOR ACFT CODE E")[0] == []
    assert notamo.closures("TWY J SOUTH OF TWY A RESTRICTED TO CODE C ACFT.")[0] == []


def test_only_whats_in_force_at_that_airport():
    record = {"icao_id": "LIMJ", "notam_id": "A1/27", "notam_effective_dtg": "202701010000",
              "notam_expire_dtg": "202701312359", "notam_text": "E) ACFT STANDS 401 AND 402 CLOSED"}
    ofp = {"notams": {"notamdrec": [record]}}
    report = notamo.report(ofp, "LIMJ", when=1798934400.0)  # 3 January 2027
    assert report.stands == ("401", "402") and report.count == 1
    assert notamo.report(ofp, "LIMJ", when=1809000000.0).stands == ()  # expired
    assert notamo.report(ofp, "LIRF", when=1798934400.0) is None


def test_atc_and_the_copilot_work_to_the_closures():
    from test_online import parked_engine

    from localtc.sim_api import NoticeItem, NoticesReport

    engine, _own = parked_engine(destination="KBFI", cruise_ft=12000)
    engine.handle(NoticesReport(t=1, icao="KPAE", stands=("S1", "S2"),
                                notices=(NoticeItem(kind="taxiway_closed", subject="A"),)))
    assert engine.notam_brief("KPAE") == "taxiway A closed, stands S1, S2 closed"
    assert engine.notam_brief("KBFI") == ""
