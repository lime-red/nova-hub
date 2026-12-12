"""A republished nodelist row holds no blob of an older nodelist (#245)."""
import hashlib

from backend.models.database import Packet
from backend.services.league_setup import _canary_for
from backend.services.providers.base import publish_nodelist


def test_republishing_clears_a_stale_blob(db_session, sample_league, sample_membership, tmp_path):
    old = b"1 HOST 2 3 4\r\n"
    db_session.add(Packet(filename="BRNODES.555", league_id=sample_league.id,
                          source_bbs_index="00", dest_bbs_index="02", sequence_number=0,
                          file_size=len(old), checksum="x", file_data=old,
                          is_processed=True, is_downloaded=True))
    db_session.commit()
    new = tmp_path / "BRNODES.555"
    new.write_bytes(b"1 HOST 2 3 4 5 6\r\n")

    assert publish_nodelist(db_session, tmp_path, sample_league, None, new) == 1

    row = db_session.query(Packet).filter_by(filename="BRNODES.555").one()
    assert row.file_data is None
    assert (row.file_size, row.checksum) == (new.stat().st_size,
                                             hashlib.sha256(new.read_bytes()).hexdigest())
    assert row.is_downloaded is False


def test_a_nodelist_blob_is_never_a_canary(db_session, sample_league):
    db_session.add(Packet(filename="BRNODES.555", league_id=sample_league.id,
                          source_bbs_index="00", dest_bbs_index="02", sequence_number=0,
                          file_size=3, checksum="x", file_data=b"1 2"))
    db_session.commit()
    name, _ = _canary_for(db_session, sample_league, 1)
    assert name == "555B0201.999"
