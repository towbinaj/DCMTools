"""Network round-trips against throwaway localhost SCPs."""

from __future__ import annotations

from pydicom.dataset import Dataset
from pynetdicom import AE, evt
from pynetdicom.sop_class import (Verification, ModalityWorklistInformationFind,
                                  ModalityPerformedProcedureStep)

from dcmtoolkit.model import Node
from dcmtoolkit.net import scu, mwl, mpps
from conftest import make_ct, save, storage_scp


def test_receiver_exposure_warning_logic():
    # Ported from De-ID: warn only when the receiver is reachable off-host with
    # no peer authentication (non-loopback bind, no allowlist, no client cert).
    from dcmtoolkit.net.scp import _exposed_without_auth
    # exposed + unauthenticated -> warn
    assert _exposed_without_auth("0.0.0.0", [], False) is True
    assert _exposed_without_auth("192.0.2.10", [], False) is True
    # loopback is never a concern
    assert _exposed_without_auth("127.0.0.1", [], False) is False
    assert _exposed_without_auth("::1", [], False) is False
    # an allowlist or a required client cert authenticates the peer -> no warn
    assert _exposed_without_auth("0.0.0.0", ["TESTPACS"], False) is False
    assert _exposed_without_auth("0.0.0.0", [], True) is False


def test_storage_commit_report_correlation():
    # T40: a Storage-Commitment result report is accepted only when its
    # Transaction UID matches the one we sent (guards against a forged/unrelated
    # N-EVENT-REPORT being taken as the result).
    ours = "1.2.3.4.5"
    match = Dataset()
    match.TransactionUID = ours
    mismatch = Dataset()
    mismatch.TransactionUID = "9.9.9.9"
    absent = Dataset()
    assert scu._commit_report_matches(match, ours) is True
    assert scu._commit_report_matches(mismatch, ours) is False
    assert scu._commit_report_matches(absent, ours) is False


def test_c_echo_success():
    ae = AE(ae_title="ECHOSCP")
    ae.add_supported_context(Verification)
    server = ae.start_server(("127.0.0.1", 0), block=False,
                             evt_handlers=[(evt.EVT_C_ECHO, lambda e: 0x0000)])
    try:
        node = Node(name="e", aetitle="ECHOSCP", host="127.0.0.1",
                    port=server.server_address[1], timeout=10)
        assert scu.c_echo("ME", node, timeout=10).success
    finally:
        server.shutdown()


def test_c_echo_calling_ae_override():
    seen = {}
    def h(e):
        seen["ae"] = str(e.assoc.requestor.ae_title).strip()
        return 0x0000
    ae = AE(ae_title="ECHOSCP")
    ae.add_supported_context(Verification)
    server = ae.start_server(("127.0.0.1", 0), block=False,
                             evt_handlers=[(evt.EVT_C_ECHO, h)])
    try:
        node = Node(name="e", aetitle="ECHOSCP", host="127.0.0.1",
                    port=server.server_address[1], calling_aetitle="OVERRIDE")
        scu.c_echo("GLOBAL", node, timeout=10)
        assert seen["ae"] == "OVERRIDE"
    finally:
        server.shutdown()


def test_c_store_roundtrip(tmp_path):
    received = []
    def h(e):
        received.append(str(e.dataset.SOPInstanceUID))
        return 0x0000
    files = [save(make_ct(), tmp_path / f"{i}.dcm") for i in range(3)]
    with storage_scp(handler=h) as node:
        res = scu.c_store("ME", node, files, workers=2)
    assert res.sent == 3 and res.failed == 0
    assert len(received) == 3


def test_worklist_query():
    item = Dataset()
    item.PatientID = "MRN1"
    item.PatientName = "DOE^JANE"
    item.AccessionNumber = "ACC1"
    item.StudyInstanceUID = "1.2.826.0.1.3680043.8.498.1"
    sps = Dataset()
    sps.Modality = "CT"
    sps.ScheduledStationAETitle = "CTSTATION"
    sps.ScheduledProcedureStepStartDate = "20260101"
    item.ScheduledProcedureStepSequence = [sps]

    def h(event):
        yield 0xFF00, item
    ae = AE(ae_title="MWLSCP")
    ae.add_supported_context(ModalityWorklistInformationFind)
    server = ae.start_server(("127.0.0.1", 0), block=False,
                             evt_handlers=[(evt.EVT_C_FIND, h)])
    try:
        node = Node(name="ris", aetitle="MWLSCP", host="127.0.0.1",
                    port=server.server_address[1], timeout=10)
        ident = mwl.build_worklist_query(sps_station_ae="CTSTATION")
        res = mwl.query_worklist("MOD", node, ident, timeout=10)
        assert len(res.datasets) == 1
        flat = mwl.flatten_item(res.datasets[0])
        assert flat["PatientID"] == "MRN1" and flat["Modality"] == "CT"
    finally:
        server.shutdown()


def test_mpps_create_and_set():
    store = {}
    def h_create(e):
        store[e.request.AffectedSOPInstanceUID] = e.attribute_list
        return 0x0000, e.attribute_list
    def h_set(e):
        inst = e.request.RequestedSOPInstanceUID
        for elem in e.attribute_list:
            store[inst][elem.tag] = elem
        return 0x0000, e.attribute_list
    ae = AE(ae_title="MPPSSCP")
    ae.add_supported_context(ModalityPerformedProcedureStep)
    server = ae.start_server(
        ("127.0.0.1", 0), block=False,
        evt_handlers=[(evt.EVT_N_CREATE, h_create), (evt.EVT_N_SET, h_set)])
    try:
        node = Node(name="ris", aetitle="MPPSSCP", host="127.0.0.1",
                    port=server.server_address[1], timeout=10)
        item = {"PatientName": "DOE^JANE", "PatientID": "MRN1",
                "StudyInstanceUID": "1.2.826.0.1.3680043.8.498.2",
                "AccessionNumber": "ACC1"}
        ds, uid = mpps.build_create(item, performed_station_ae="MOD",
                                    modality="CT")
        ok, _ = mpps.mpps_create("MOD", node, ds, uid, timeout=10)
        assert ok and str(store[uid].PerformedProcedureStepStatus) == "IN PROGRESS"
        set_ds = mpps.build_set("COMPLETED", [{"SeriesInstanceUID": "1.2.3",
                                               "refs": [("1.2.840.10008.5.1.4.1.1.2",
                                                         "1.2.3.4")]}])
        ok2, _ = mpps.mpps_set("MOD", node, set_ds, uid, timeout=10)
        assert ok2 and str(store[uid].PerformedProcedureStepStatus) == "COMPLETED"
    finally:
        server.shutdown()


def test_c_move_destination_unknown_is_error():
    # A C-MOVE the source PACS refuses (move destination unknown, 0xA801) must
    # be reported as an error -- not the old silent "0 moved, 0 errors".
    from pynetdicom.sop_class import StudyRootQueryRetrieveInformationModelMove

    def handle_move(event):
        yield (None, None)   # destination unknown -> SCP responds 0xA801
        yield 0

    ae = AE(ae_title="MOVESCP")
    ae.add_supported_context(StudyRootQueryRetrieveInformationModelMove)
    server = ae.start_server(("127.0.0.1", 0), block=False,
                             evt_handlers=[(evt.EVT_C_MOVE, handle_move)])
    try:
        node = Node(name="p", aetitle="MOVESCP", host="127.0.0.1",
                    port=server.server_address[1], timeout=10)
        ident = scu.build_query("STUDY", StudyInstanceUID="1.2.3")
        res = scu.c_move("ME", node, "UNKNOWNDEST", ident, timeout=10)
        assert res.ok is False
        assert res.status_code == 0xA801
        assert "MOVE NOT CONFIRMED" in res.message
        assert "destination unknown" in res.message.lower()
    finally:
        server.shutdown()


def test_c_move_success_confirmed():
    # A move the source PACS confirms (final status 0x0000) with the object
    # delivered reports ok=True and a completed count.
    from pynetdicom.sop_class import (StudyRootQueryRetrieveInformationModelMove,
                                      CTImageStorage)
    ds = make_ct()
    received = []

    def store_h(e):
        received.append(str(e.dataset.SOPInstanceUID))
        return 0x0000

    dest = AE(ae_title="DESTSCP")
    dest.add_supported_context(CTImageStorage)
    dest_server = dest.start_server(("127.0.0.1", 0), block=False,
                                    evt_handlers=[(evt.EVT_C_STORE, store_h)])
    store_port = dest_server.server_address[1]

    def handle_move(event):
        yield ("127.0.0.1", store_port)   # resolve dest AE -> addr/port
        yield 1                           # one sub-operation
        yield 0xFF00, ds                  # the object to C-STORE

    mv = AE(ae_title="MOVESCP")
    mv.add_supported_context(StudyRootQueryRetrieveInformationModelMove)
    mv.add_requested_context(CTImageStorage)   # for the C-STORE sub-op
    mv_server = mv.start_server(("127.0.0.1", 0), block=False,
                                evt_handlers=[(evt.EVT_C_MOVE, handle_move)])
    try:
        node = Node(name="p", aetitle="MOVESCP", host="127.0.0.1",
                    port=mv_server.server_address[1], timeout=10)
        ident = scu.build_query("STUDY",
                                StudyInstanceUID=str(ds.StudyInstanceUID))
        res = scu.c_move("ME", node, "DESTSCP", ident, timeout=10)
        assert res.ok is True
        assert res.status_code == 0x0000
        assert res.completed == 1 and res.failed == 0
        assert len(received) == 1
    finally:
        mv_server.shutdown()
        dest_server.shutdown()


def test_receiver_allowlist_rejects_unlisted_calling_ae(tmp_path):
    # T50: with an allowlist set, the Store SCP accepts a listed calling AE and
    # rejects an unlisted one. Bound to loopback so no firewall prompt.
    from dcmtoolkit.net.scp import StoreSCP
    from dcmtoolkit.store.processing import ReceiverConfig
    cfg = ReceiverConfig(aetitle="STORESCP", port=0, bind_host="127.0.0.1",
                         save_folder=str(tmp_path),
                         allowed_calling_aes=["GOODAE"])
    scp = StoreSCP(cfg)
    scp.start()
    try:
        port = scp._server.server_address[1]
        good = Node(name="r", aetitle="STORESCP", host="127.0.0.1", port=port,
                    calling_aetitle="GOODAE", timeout=10)
        bad = Node(name="r", aetitle="STORESCP", host="127.0.0.1", port=port,
                   calling_aetitle="EVILAE", timeout=10)
        assert scu.c_echo("x", good, timeout=10).success
        assert not scu.c_echo("x", bad, timeout=10).success
    finally:
        scp.stop()


def test_receiver_no_allowlist_accepts_any_caller(tmp_path):
    from dcmtoolkit.net.scp import StoreSCP
    from dcmtoolkit.store.processing import ReceiverConfig
    cfg = ReceiverConfig(aetitle="STORESCP", port=0, bind_host="127.0.0.1",
                         save_folder=str(tmp_path))      # empty allowlist
    scp = StoreSCP(cfg)
    scp.start()
    try:
        port = scp._server.server_address[1]
        any_ae = Node(name="r", aetitle="STORESCP", host="127.0.0.1", port=port,
                      calling_aetitle="WHOEVER", timeout=10)
        assert scu.c_echo("x", any_ae, timeout=10).success
    finally:
        scp.stop()
