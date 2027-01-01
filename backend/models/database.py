"""
Database models for Nova Hub

SQLAlchemy ORM models for all database entities.
"""

import secrets

from typing import Optional

import bcrypt
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    LargeBinary,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Session, declarative_base, relationship

from backend.core.clock import utcnow

# Base class for all models
Base = declarative_base()


class SysopUser(Base):
    """A person who signs in to the console: an admin, or a sysop.

    Sysops sign in through the identity provider and have no password here:
    idp_subject is the provider's ID for them and email is as the provider
    verified it. The local admin keeps a password (the break-glass login) and
    may also be linked to a provider identity. See
    backend/services/sysop_accounts.py.
    """

    __tablename__ = "sysop_users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, nullable=False, index=True)
    email = Column(String(100), unique=True, nullable=True)
    hashed_password = Column(String(255), nullable=True)  # None: provider sign-in only
    idp_subject = Column(String(64), unique=True, nullable=True, index=True)
    full_name = Column(String(100), nullable=True)
    is_active = Column(Boolean, default=True)
    is_superuser = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utcnow)
    last_login = Column(DateTime, nullable=True)
    # Every console session carries this; changing it ends them all: a new
    # password, a provider identity replaced or removed, a rename, a disable
    # (#411). None on accounts from before it, matching their old tokens.
    session_generation = Column(String(64), nullable=True,
                                default=lambda: secrets.token_hex(16))

    owned_clients = relationship("Client", secondary="client_owners", back_populates="owners",
                                 order_by="Client.bbs_name")

    def verify_password(self, password: str) -> bool:
        """Verify password against hash using bcrypt directly"""
        if not self.hashed_password:
            return False
        return bcrypt.checkpw(password.encode('utf-8'), self.hashed_password.encode('utf-8'))

    @staticmethod
    def hash_password(password: str) -> str:
        """Hash a password using bcrypt directly"""
        return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')


class Client(Base):
    """OAuth clients representing remote BBS nodes"""

    __tablename__ = "clients"

    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(String(64), unique=True, nullable=False, index=True)
    client_secret = Column(String(128), nullable=False)
    # A rotation can keep the replaced secret working for a few hours, and a
    # rotation that stops it at once ends the tokens issued before it. See
    # backend/services/client_secrets.py.
    previous_client_secret = Column(String(128), nullable=True)
    previous_secret_expires_at = Column(DateTime, nullable=True)
    tokens_valid_after = Column(DateTime, nullable=True)
    bbs_name = Column(String(100), nullable=False)
    contact_email = Column(String(100), nullable=True)
    contact_name = Column(String(100), nullable=True)
    # Nodelist presentation fields. Properties of the BBS, not of any one
    # league membership, so they are the same in every nodelist it appears in.
    city = Column(String(50), nullable=True)
    state = Column(String(50), nullable=True)
    country = Column(String(50), nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=utcnow)
    last_seen = Column(DateTime, nullable=True)
    # The Verify step of onboarding: when the node first signed in with its
    # credentials, and first uploaded a packet. Set once, never moved.
    first_token_at = Column(DateTime, nullable=True)
    first_upload_at = Column(DateTime, nullable=True)
    # The User-Agent of its last token request, e.g. "nova-client-py/0.6.0".
    last_user_agent = Column(String(100), nullable=True)

    # Relationships
    packets_uploaded = relationship(
        "Packet", foreign_keys="Packet.source_client_id", back_populates="source_client"
    )
    packets_received = relationship(
        "Packet", foreign_keys="Packet.dest_client_id", back_populates="dest_client"
    )
    league_memberships = relationship("LeagueMembership", back_populates="client")
    ftn_addresses = relationship(
        "FtnAddress", back_populates="client", order_by="FtnAddress.address"
    )
    owners = relationship("SysopUser", secondary="client_owners",
                          back_populates="owned_clients", order_by="SysopUser.username")

    @staticmethod
    def generate_client_secret() -> str:
        """Generate a secure client secret"""
        return secrets.token_urlsafe(32)


class ClientOwner(Base):
    """A sysop who runs a BBS, and so sees it in the console.

    A join rather than a column on clients: boards have co-sysops, and one
    sysop can run two boards. Only admins add or remove owners.
    """

    __tablename__ = "client_owners"

    sysop_user_id = Column(Integer, ForeignKey("sysop_users.id", ondelete="CASCADE"),
                           primary_key=True)
    client_id = Column(Integer, ForeignKey("clients.id", ondelete="CASCADE"),
                       primary_key=True, index=True)
    created_at = Column(DateTime, default=utcnow)
    created_by = Column(String(50), nullable=True)  # the admin's username


class AuditEvent(Base):
    """Who did what to whom, and when: approvals, links, owners, roles, secrets.

    Append-only. The actor and target are kept as text as well as ids, so the
    record still reads after either is deleted. See backend/services/audit.py.
    """

    __tablename__ = "audit_events"

    id = Column(Integer, primary_key=True, index=True)
    at = Column(DateTime, nullable=False, default=utcnow, index=True)
    actor_user_id = Column(Integer, nullable=True)  # None: the hub, or someone signed out
    actor = Column(String(100), nullable=True)
    action = Column(String(50), nullable=False, index=True)  # e.g. "owner.added"
    target_type = Column(String(30), nullable=True)  # "client", "user", ...
    target_id = Column(Integer, nullable=True)
    target = Column(String(100), nullable=True)
    detail = Column(Text, nullable=True)
    ip = Column(String(45), nullable=True)

    __table_args__ = (Index("ix_audit_events_target", "target_type", "target_id"),)


class FtnAddress(Base):
    """A FidoNet-style address owned by one BBS.

    An address is a property of the BBS, not of a league membership: it is
    unique across the whole hub, so two BBSes can never be handed the same
    one, and a membership points at one of its own BBS's addresses rather
    than carrying a free-text copy. A BBS may hold several (one per network,
    or old and new). Only admins assign them -- a sysop changing their own
    address would break every league that routes to it.
    """

    __tablename__ = "ftn_addresses"

    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(Integer, ForeignKey("clients.id"), nullable=False, index=True)
    address = Column(String(50), nullable=False, unique=True, index=True)  # zone:net/node
    created_at = Column(DateTime, default=utcnow)

    client = relationship("Client", back_populates="ftn_addresses")
    memberships = relationship("LeagueMembership", back_populates="ftn_address")

    @staticmethod
    def get_or_create(db: Session, client_id: int, address: str) -> "FtnAddress":
        """The client's existing row for this address, or a new (unflushed) one.

        Raises ValueError if another BBS already holds the address.
        """
        address = address.strip()
        existing = db.query(FtnAddress).filter(FtnAddress.address == address).first()
        if existing:
            if existing.client_id != client_id:
                raise ValueError(f"{address} already belongs to client {existing.client_id}")
            return existing
        row = FtnAddress(client_id=client_id, address=address)
        db.add(row)
        return row


class ClaimLink(Base):
    """A single-use link that hands a BBS its client credentials.

    Replaces sending a client secret over chat. Only the token's SHA-256 is
    stored, and the secret does not exist until the link is claimed: claiming
    generates it, shows it on that one page, and stores only its hash. A link
    that someone else got to first says so -- when, and from what IP -- which
    is the signal for the admin to issue another.

    Issuing a link supersedes any outstanding one for the same BBS. See
    backend/services/claim_links.py.
    """

    __tablename__ = "claim_links"

    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(Integer, ForeignKey("clients.id"), nullable=False, index=True)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    issued_by = Column(String(50), nullable=True)  # the admin's username
    issued_at = Column(DateTime, nullable=False, default=utcnow)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    used_ip = Column(String(45), nullable=True)
    superseded_at = Column(DateTime, nullable=True)
    # Set: only this account, signed in, can claim it, so a forwarded link is
    # useless to anyone else. None: an "unbound" link, which anyone holding it
    # can claim -- for a BBS whose sysop has no account.
    user_id = Column(Integer, ForeignKey("sysop_users.id", ondelete="SET NULL"), nullable=True,
                     index=True)

    client = relationship("Client")
    user = relationship("SysopUser")


class RelinkLink(Base):
    """A single-use link that connects a sign-in to an existing hub account.

    The admin issues one for an account; whoever opens it and signs in through
    the identity provider has that identity bound to the account. It is how an
    account that predates provider sign-in (the admin's own, a sysop added by
    hand) gets one, and how a sysop who lost their email gets back in: the new
    identity replaces the old. Like a claim link: only the token's hash is
    kept, it expires, and issuing another supersedes it. See
    backend/services/relink_links.py.
    """

    __tablename__ = "relink_links"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("sysop_users.id", ondelete="CASCADE"), nullable=False,
                     index=True)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    issued_by = Column(String(50), nullable=True)
    issued_at = Column(DateTime, nullable=False, default=utcnow)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    used_ip = Column(String(45), nullable=True)
    superseded_at = Column(DateTime, nullable=True)

    user = relationship("SysopUser")


class Application(Base):
    """A sysop asking to join: a new BBS, or an existing BBS asking for more leagues.

    The queue the admin approves from. A "join" carries the BBS's details as
    the sysop gave them; approving it creates the BBS, makes the applicant its
    owner, adds the granted memberships and issues a claim link bound to the
    applicant. A "leagues" request names a BBS the applicant already owns and
    needs no new credentials. Rows are kept after review: they are the record
    of who asked for what and what was decided. See
    backend/services/applications.py.
    """

    __tablename__ = "applications"

    id = Column(Integer, primary_key=True, index=True)
    kind = Column(String(10), nullable=False)  # "join" or "leagues"
    user_id = Column(Integer, ForeignKey("sysop_users.id", ondelete="SET NULL"), nullable=True,
                     index=True)
    applicant = Column(String(50), nullable=False)  # username, kept if the account goes
    # The BBS a "leagues" request is for; for a "join", the one approval created.
    client_id = Column(Integer, ForeignKey("clients.id", ondelete="SET NULL"), nullable=True,
                       index=True)
    status = Column(String(10), nullable=False, default="pending", index=True)

    bbs_name = Column(String(100), nullable=False)
    sysop_name = Column(String(100), nullable=True)
    email = Column(String(100), nullable=True)
    city = Column(String(50), nullable=True)
    state = Column(String(50), nullable=True)
    country = Column(String(50), nullable=True)
    address = Column(String(200), nullable=True)  # telnet or web address
    os = Column(String(10), nullable=True)  # "windows" or "linux"
    league_ids = Column(JSON, nullable=False, default=list)  # leagues asked for
    note = Column(Text, nullable=True)

    created_at = Column(DateTime, nullable=False, default=utcnow)
    reviewed_by = Column(String(50), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    decision_note = Column(Text, nullable=True)
    # What approval granted: [{"league_id", "bbs_index", "ftn_address"}, ...]
    granted = Column(JSON, nullable=True)

    user = relationship("SysopUser")
    client = relationship("Client")


class League(Base):
    """Game leagues (BRE or FE)"""

    __tablename__ = "leagues"
    # A league is its number and game: two rows for 555B would split its packets.
    __table_args__ = (Index("uq_leagues_number_game", "league_id", "game_type", unique=True),)

    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(String(10), nullable=False, index=True)  # e.g., "555"
    game_type = Column(String(1), nullable=False)  # 'B' BRE, 'F' FE, 'I' IB
    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=utcnow)

    # Dosemu configuration
    dosemu_path = Column(String(255), nullable=True)
    game_executable = Column(String(100), nullable=True)

    # The hub's own FidoNet address within this league. Per-league, so it
    # cannot live in [hub] config next to the hub's name and index.
    # NodelistGenerator will not write a nodelist while this is unset.
    hub_fidonet_address = Column(String(50), nullable=True)

    # Whether the hub's nodelist entry carries the game's "N HOST x y z"
    # routing directive. True for every live league; 013 predates the
    # convention and uses a bare index.
    hub_routes_mail = Column(Boolean, default=True)

    # BRE and FE: the hub's game runs REQUEST every recon_request_minutes, so
    # every board sends a fresh Recon Update (#185). recon_requested_at is the
    # last one, kept here so a restart does not send another early. See
    # backend/services/recon_request.py.
    recon_request = Column(Boolean, nullable=False, default=False, server_default="0")
    recon_request_minutes = Column(Integer, nullable=False, default=360, server_default="360")
    recon_requested_at = Column(DateTime, nullable=True)
    # Immortal Barons: the roster writes the hub's line as "1 RELAY", a board
    # with no players, shown to players only in Travel Times (#243). On for a
    # new IB league; leagues that existed before the column stay off until an
    # admin turns it on, since realms already on the hub's board could no
    # longer be played.
    ib_hub_relay = Column(Boolean, nullable=False, server_default="0",
                          default=lambda ctx: ctx.get_current_parameters().get("game_type") == "I")
    # A test league, not for the public (#291). Still open to apply for; the
    # join form labels it and lists it last. Off by default.
    is_test = Column(Boolean, nullable=False, default=False, server_default="0")

    # Relationships
    packets = relationship("Packet", back_populates="league")
    processing_runs = relationship("ProcessingRun", back_populates="league")
    memberships = relationship("LeagueMembership", back_populates="league")
    # The hub's own copy of the league's game; None until there is one.
    # backend.services.league_games.league_game() resolves it into paths.
    install = relationship("LeagueGame", uselist=False, back_populates="league")

    @property
    def full_id(self) -> str:
        """Return full league identifier (e.g., '555B')"""
        return f"{self.league_id}{self.game_type}"


class ClientLeaguePoll(Base):
    """When a client last asked for a league's packets.

    Written by the service API's packet listing, at most once a minute per row
    (see POLL_WRITE_EVERY in api/service/packets.py), whether or not the client
    is a member: a client polling a league it was dropped from shows up too.
    clients.last_seen is not this: it moves with every token, for any league.
    """

    __tablename__ = "client_league_polls"

    client_id = Column(Integer, ForeignKey("clients.id"), primary_key=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), primary_key=True)
    first_poll_at = Column(DateTime, nullable=False, default=utcnow)
    last_poll_at = Column(DateTime, nullable=False, default=utcnow)
    last_user_agent = Column(String(100), nullable=True)


class LeagueMembership(Base):
    """Tracks which clients are members of which leagues"""

    __tablename__ = "league_memberships"
    # One per BBS per league; re-adding a BBS reactivates its row.
    __table_args__ = (Index("uq_league_memberships_league_client", "league_id", "client_id",
                            unique=True),)

    id = Column(Integer, primary_key=True, index=True)
    client_id = Column(Integer, ForeignKey("clients.id"), nullable=False)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=False)
    joined_at = Column(DateTime, default=utcnow)
    is_active = Column(Boolean, default=True)
    bbs_index = Column(Integer, nullable=True, index=True)  # BBS ID (1-255)
    # One of this client's own addresses; see FtnAddress.
    ftn_address_id = Column(Integer, ForeignKey("ftn_addresses.id"), nullable=True, index=True)
    # Immortal Barons: the board's packet-signing public key, from its
    # -gen-board-key (64 hex). The seventh line of its ibnodes.dat entry.
    board_key = Column(String(64), nullable=True)

    # Relationships
    client = relationship("Client", back_populates="league_memberships")
    league = relationship("League", back_populates="memberships")
    ftn_address = relationship("FtnAddress", back_populates="memberships")

    @property
    def fidonet_address(self) -> Optional[str]:
        """The address this BBS uses in this league, as text (read-only)."""
        return self.ftn_address.address if self.ftn_address else None


class Packet(Base):
    """Uploaded game packets"""

    __tablename__ = "packets"
    __table_args__ = (
        # Every client poll: this league's packets for this board, not yet taken.
        Index("ix_packets_league_dest_downloaded", "league_id", "dest_bbs_index", "downloaded_at"),
        Index("ix_packets_processing_run_id", "processing_run_id"),
        # One row of one upload: every download, and every file collect_outbound
        # files per board. With only the two indexes above, SQLite without
        # statistics took (league, dest) and walked every packet the board was
        # ever sent: 2 s processing runs became 40 s on prod at 478k rows (#186).
        # Three equalities outrank two whether or not ANALYZE has run.
        Index("ix_packets_league_filename_dest", "league_id", "filename", "dest_bbs_index"),
        # A board's packets, newest first (SQLite keys every index on id last):
        # the league status page and member_watch, per board, by sender.
        # 3.3 s -> 0.3 s for prod's league pages (#186).
        Index("ix_packets_league_source", "league_id", "source_bbs_index"),
        # A board's traffic by time: the client list's 24-hour counts and its
        # last packet either way, read from the index alone (#363).
        # ix_packets_league_source stays: it keeps a board's packets in id
        # order, which the newest-first lookups need.
        Index("ix_packets_league_source_uploaded", "league_id", "source_bbs_index", "uploaded_at"),
        Index("ix_packets_league_dest_uploaded", "league_id", "dest_bbs_index", "uploaded_at"),
        # The packets a processing run picks up: none to a handful, out of every
        # packet ever. Without it each run read the whole table (#186).
        Index("ix_packets_unprocessed", "id", sqlite_where=text("processed_at IS NULL")),
    )

    id = Column(Integer, primary_key=True, index=True)
    filename = Column(String(50), nullable=False, index=True)  # e.g., "555B0201.001"

    # Parsed from filename
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=False)
    source_bbs_index = Column(String(2), nullable=False)  # Hex (e.g., "02")
    dest_bbs_index = Column(String(2), nullable=False)  # Hex (e.g., "01")
    sequence_number = Column(Integer, nullable=False)  # 0-999; IB: a counter

    # Client references
    source_client_id = Column(Integer, ForeignKey("clients.id"), nullable=True)
    dest_client_id = Column(Integer, ForeignKey("clients.id"), nullable=True)

    # Packet data (file_data is now deprecated; files are stored on disk)
    file_data = Column(LargeBinary, nullable=True)
    file_size = Column(Integer, nullable=False)
    checksum = Column(String(64), nullable=True)  # SHA256 hash

    # Status tracking
    uploaded_at = Column(DateTime, default=utcnow, index=True)
    downloaded_at = Column(DateTime, nullable=True)
    processed_at = Column(DateTime, nullable=True)
    processing_run_id = Column(Integer, ForeignKey("processing_runs.id"), nullable=True)

    # Flags
    is_processed = Column(Boolean, default=False)
    is_downloaded = Column(Boolean, default=False)
    has_error = Column(Boolean, default=False)
    error_message = Column(Text, nullable=True)

    # The hub's own BRE or FE read this file and threw it away as a duplicate
    # (game_ignored, #402): the run that found it, the file of that run the
    # game read in its place (None: a file from an earlier run), and what the
    # file held, as JSON [{type, src, dst, size}], kept here because a reused
    # name overwrites the file in packets/processed.
    game_ignored_run_id = Column(Integer, nullable=True)
    game_duplicate_of = Column(String(50), nullable=True)
    game_ignored_records = Column(Text, nullable=True)
    # IB: why its game refused the packet, in its words (game_refused, #407).
    game_ignored_reason = Column(Text, nullable=True)
    # An admin dismissed the mark above from Member Status (#417): when, and
    # who. The mark and the packet stay; only the display lets it go.
    game_ignore_dismissed_at = Column(DateTime, nullable=True)
    game_ignore_dismissed_by = Column(String(50), nullable=True)

    # Relationships
    league = relationship("League", back_populates="packets")
    source_client = relationship(
        "Client", foreign_keys=[source_client_id], back_populates="packets_uploaded"
    )
    dest_client = relationship(
        "Client", foreign_keys=[dest_client_id], back_populates="packets_received"
    )
    processing_run = relationship("ProcessingRun", back_populates="packets")


class ProcessingRun(Base):
    """Batch processing runs via Dosemu"""

    __tablename__ = "processing_runs"

    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=True)

    # Run details
    started_at = Column(DateTime, default=utcnow, index=True)
    completed_at = Column(DateTime, nullable=True)
    status = Column(String(20), default="running")  # running, completed, failed

    # Statistics
    packets_processed = Column(Integer, default=0)
    packets_failed = Column(Integer, default=0)
    # Packets copied into a game's inbound folder that the game never ingested.
    # Non-zero means a bad inbound path in BBS.CFG or a mid-run crash; the files
    # are left in place and retried on the next run, so this returning to zero is
    # the all-clear.
    packets_unconsumed = Column(Integer, default=0)
    # Files a game left in its OUTBOUND that are not its own league's: moved
    # aside to <data_dir>/quarantine/<run id>/ and never routed.
    packets_quarantined = Column(Integer, default=0)
    exit_code = Column(Integer, nullable=True)

    # Logs
    stdout_log = Column(Text, nullable=True)
    stderr_log = Column(Text, nullable=True)
    dosemu_log = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)

    # Relationships
    league = relationship("League", back_populates="processing_runs")
    items = relationship("ProcessingRunItem", back_populates="run",
                         cascade="all, delete-orphan")
    packets = relationship("Packet", back_populates="processing_run")
    files = relationship("ProcessingRunFile", back_populates="processing_run")


class ProcessingRunItem(Base):
    """One data item the game moved between two nodes, read from the transcript.

    With /DETAILED the game names every item it compresses or decompresses --
    type, source node, destination node -- and that is the only record anywhere
    of what actually crossed the wire. It is kept here rather than re-read from
    ProcessingRun.dosemu_log on demand because retention drops transcripts after
    30 days, and the whole value of this table is being able to look back
    further than that. The rows are small: a busy run yields about twenty.

    Node numbers are the game's own (1, 2, 3...), not BBS indices, because that
    is what the transcript prints.
    """

    __tablename__ = "processing_run_items"

    # The view's main query is "this league, lately", so league and time are one
    # composite index rather than two separate ones.
    __table_args__ = (
        Index("ix_processing_run_items_league_occurred", "league_id", "occurred_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    # Unset once retention has rolled the run up into processing_run_days
    # (#223): the item outlives its run, which is the point of this table.
    processing_run_id = Column(Integer, ForeignKey("processing_runs.id"), nullable=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=True)

    # When the run that carried this item started. Denormalised from the run so
    # the common query needs no join.
    occurred_at = Column(DateTime)

    direction = Column(String(3), nullable=False)          # "in" or "out"
    item_type = Column(String(40), nullable=False, index=True)
    src_node = Column(Integer, nullable=True)
    dst_node = Column(Integer, nullable=True)
    size_before = Column(Integer, nullable=True)
    size_after = Column(Integer, nullable=True)
    phase = Column(String(60), nullable=True)

    run = relationship("ProcessingRun", back_populates="items")


class ProcessingRunLeague(Base):
    """A league a processing run worked on (#223).

    A run processes every league with work at once, so its own league_id is
    unset. Which leagues it was in used to be read back from the packets it
    carried and the files it made, but retention deletes both long before the
    run itself goes: an IB league's packets after 14 days, every file row after
    30. So the run says which leagues it worked on, here, when it finishes.
    """

    __tablename__ = "processing_run_leagues"

    processing_run_id = Column(Integer, ForeignKey("processing_runs.id", ondelete="CASCADE"),
                               primary_key=True)
    league_id = Column(Integer, ForeignKey("leagues.id", ondelete="CASCADE"),
                       primary_key=True, index=True)


class ProcessingRunDay(Base):
    """One day's processing runs, counted, once the runs themselves are gone (#223).

    Retention rolls a run older than `[processing] run_history_days` into the
    row for its day: one row with no league for the whole hub, which counts each
    run once, and one row for each league the run worked on. A run in two
    leagues counts in both of theirs.
    """

    __tablename__ = "processing_run_days"
    __table_args__ = (
        Index("ix_processing_run_days_day_league", "day", "league_id"),
    )

    id = Column(Integer, primary_key=True)
    day = Column(Date, nullable=False)
    league_id = Column(Integer, ForeignKey("leagues.id", ondelete="CASCADE"), nullable=True)
    runs = Column(Integer, nullable=False, default=0)
    completed = Column(Integer, nullable=False, default=0)
    failed = Column(Integer, nullable=False, default=0)
    # Failed, or left packets unconsumed or quarantined: the console's filter.
    problems = Column(Integer, nullable=False, default=0)
    packets_processed = Column(Integer, nullable=False, default=0)
    packets_failed = Column(Integer, nullable=False, default=0)
    packets_unconsumed = Column(Integer, nullable=False, default=0)
    packets_quarantined = Column(Integer, nullable=False, default=0)


class AttackSighting(Base):
    """One individual attack (BRE) or attack (IB), or its result, inside one
    packet the hub carried.

    An attack is usually seen more than once: under HOST routing the attacker's
    upload carries it to the hub, and the hub's own game repacks it into the
    packet for the target. Its result makes the same trip back. The attack ID
    (BRE: 8 bytes the game generates, echoed verbatim in the result; IB: the
    sending board's number for it, echoed likewise) ties every
    sighting together, so grouping by it gives the attack's whole journey --
    which is what tells a Missing In Transit apart from a slow board.

    Deliberately no unit counts: they are hidden game state, and nothing about
    tracing an attack needs them. See backend/services/bre_packet.py.
    """

    __tablename__ = "attack_sightings"

    __table_args__ = (
        Index("ix_attack_sightings_league_stamp", "league_id", "stamp"),
    )

    id = Column(Integer, primary_key=True, index=True)
    # BRE: the 8-byte ID in hex. IB: "<game start>.<origin node>.<id>" (ib_packet).
    attack_id = Column(String(40), nullable=False, index=True)
    is_result = Column(Boolean, nullable=False, default=False)
    packet_id = Column(Integer, ForeignKey("packets.id"), nullable=False, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=False)

    # Game planet numbers, which are the league's BBS indices.
    from_planet = Column(Integer, nullable=False)
    to_planet = Column(Integer, nullable=False)
    # Realm letters on from_planet and to_planet. IB realms have no letter.
    attacker = Column(String(1), nullable=True)
    target = Column(String(1), nullable=True)
    attack_type = Column(String(20), nullable=True)
    # The realms' names as the hub knew them when it read this packet -- not as
    # they are now: a letter is reused after a reset or a deleted realm. IB
    # packets name realms outright; for BRE they come from realm_names.
    attacker_name = Column(String(64), nullable=True)
    target_name = Column(String(64), nullable=True)

    # Attack: when the attacker's session began -- the Date: on their MIT report.
    # Result: when the defender's game resolved it.
    stamp = Column(DateTime, nullable=True)

    packet = relationship("Packet")


class TrafficSighting(Base):
    """One piece of InterBBS traffic other than an attack, inside one packet.

    Terrorist, Bombing and Special Ops and their results, trade deals, spy
    reports, messages, and a Gooie's arrival, daily results and News notices.
    As with attacks, only who sent what to whom: the
    contents are hidden game state, read back from the packet only for an
    admin who asks (and a Message's text, never). The same record relayed by
    the hub is the same bytes, so `event_key` -- a hash of them -- groups the
    sightings of one event. See bre_packet.traffic().
    """

    __tablename__ = "traffic_sightings"

    id = Column(Integer, primary_key=True, index=True)
    event_key = Column(String(16), nullable=False, index=True)
    packet_id = Column(Integer, ForeignKey("packets.id"), nullable=False, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=False, index=True)
    record_type = Column(Integer, nullable=False)
    kind = Column(String(30), nullable=False)        # the game's name, or a Gooie News kind
    # The board that wrote the record and the board it is for.
    from_planet = Column(Integer, nullable=False)
    to_planet = Column(Integer, nullable=False)
    from_letter = Column(String(1), nullable=True)
    to_letter = Column(String(1), nullable=True)
    from_player = Column(Integer, nullable=True)
    to_player = Column(Integer, nullable=True)
    # Realm names at the time the packet was read, as for AttackSighting.
    from_name = Column(String(64), nullable=True)
    to_name = Column(String(64), nullable=True)
    # Message only: comma-separated player IDs, or -999 for every planet.
    recipients = Column(String(300), nullable=True)
    # Message only: the recipients' names, in order, where they were known
    # (null for one that was not); IB names recipients rather than numbering them.
    recipient_names = Column(JSON, nullable=True)
    # A send and its result share this, as do a Gooie's notices; role says
    # which this is ("send", "result", "notice"). See bre_packet.traffic().
    chain = Column(String(64), nullable=True, index=True)
    role = Column(String(8), nullable=True)
    stamp = Column(DateTime, nullable=True)

    packet = relationship("Packet")


class RealmName(Base):
    """Who holds each realm slot on a BRE planet, as last announced.

    Each planet's Recon Update lists its realms by slot: slot 0 is realm A. The
    hub keeps the latest one per slot so it can name the realms in a sighting
    when it reads the packet. A slot changes hands after a reset or when a realm
    is deleted and its letter reused, which is why sightings copy the name
    rather than join to this table.
    """

    __tablename__ = "realm_names"

    league_id = Column(Integer, ForeignKey("leagues.id"), primary_key=True)
    planet = Column(Integer, primary_key=True)
    letter = Column(String(1), primary_key=True)
    player_id = Column(Integer, nullable=True)
    name = Column(String(64), nullable=False)
    packet_id = Column(Integer, ForeignKey("packets.id"), nullable=True)
    seen_at = Column(DateTime, nullable=True)


class GameImage(Base):
    """A finished install of one game version that the hub's games are made
    from: for BRE and FE a clean game tree, for IB the binary.

    Its files are in `[games] images`/<dirname>, with a manifest.json listing
    every file and folder and its sha256. Never changed in place: a fixed image
    is a new row.
    """

    __tablename__ = "game_images"

    id = Column(Integer, primary_key=True, index=True)
    game_type = Column(String(1), nullable=False)  # 'B', 'F', 'I'
    version = Column(String(50), nullable=False)
    dirname = Column(String(100), nullable=False, unique=True)
    manifest_sha256 = Column(String(64), nullable=False)
    # Where it came from: the path it was imported from, "make_golden" or "upload"
    source = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=utcnow)

    games = relationship("LeagueGame", back_populates="image")


class LeagueGame(Base):
    """The hub's own game for one league: which folder, made from which image,
    and whether it may run.

    The folder is a name, B015, F015 or I015, inside `[games] root`; every path
    in it (INBOUND, OUTBOUND, the DOS path) follows from that, so nothing about
    where a league's game is lives in config.toml.
    """

    __tablename__ = "league_games"

    league_id = Column(Integer, ForeignKey("leagues.id"), primary_key=True)
    folder = Column(String(8), nullable=False, unique=True)
    # Null for a game installed before images existed.
    image_id = Column(Integer, ForeignKey("game_images.id"), nullable=True)
    # IB: the public half of the hub's signing key (64 hex), node 1's roster line.
    hub_board_key = Column(String(64), nullable=True)
    # provisioning -> installed -> ready, or failed. Only a ready game runs.
    state = Column(String(20), nullable=False, default="ready")
    preflight_ok = Column(Boolean, nullable=True)
    preflight_at = Column(DateTime, nullable=True)
    preflight_problems = Column(JSON, nullable=True)  # list of strings

    league = relationship("League", back_populates="install")
    image = relationship("GameImage", back_populates="games")


class LeagueGameSettings(Base):
    """The League Coordinator's settings, as last broadcast in a Configupdate.

    Only what the attack view needs: `lost_attack_days` is the MIT window, and it
    is a league setting (default 7), so judging an attack against a fixed number
    would be wrong for any league that changed it.
    """

    __tablename__ = "league_game_settings"

    league_id = Column(Integer, ForeignKey("leagues.id"), primary_key=True)
    game_started_at = Column(DateTime, nullable=True)
    protection_turns = Column(Integer, nullable=True)
    indiv_attacks_per_day = Column(Integer, nullable=True)
    lost_attack_days = Column(Integer, nullable=True)
    # Every reset-editor setting decoded, by catalogue field id (bre_packet).
    settings = Column(JSON, nullable=True)
    packet_id = Column(Integer, ForeignKey("packets.id"), nullable=True)
    seen_at = Column(DateTime, nullable=True)


class GameReset(Base):
    """One reset of a league's game: a draft, one under way, or one done.

    Drafted and performed from the console (backend/services/game_reset/).
    `settings` is keyed by the field ids in game_reset/fields.py. A league has
    at most one draft. Every reset is league-wide.

    `kind` "reset" is that. An Immortal Barons league's other console orders
    are kept here too, since they run as a reset does (perform.py): "rules",
    the draft's rules sent without a reset; "freeze", with its message in
    `notes`; and "thaw". Only a reset starts or ends a game.

    A reset's end is the next applied reset's `applied_at`; it is worked out
    when read, never stored, so it cannot go stale.
    """

    __tablename__ = "game_resets"

    __table_args__ = (
        Index("uq_game_resets_one_draft", "league_id", unique=True,
              sqlite_where=text("status = 'draft'")),
        # One reset under way on the whole hub, which start() checks and this
        # makes sure of: two would drive dosemu at once.
        Index("uq_game_resets_one_applying", "status", unique=True,
              sqlite_where=text("status = 'applying'")),
    )

    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=False, index=True)
    status = Column(String(10), nullable=False, default="draft")  # draft/applying/applied/failed
    kind = Column(String(10), nullable=False, default="reset", server_default="reset")
    source = Column(String(10), nullable=False, default="console")  # console/observed
    settings = Column(JSON, nullable=False)
    notes = Column(Text, nullable=True)
    # Bumped on every save; a save must name the version it edited.
    version = Column(Integer, nullable=False, default=1)

    created_by = Column(String(50), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_by = Column(String(50), nullable=True)
    updated_at = Column(DateTime, default=utcnow)
    applied_by = Column(String(50), nullable=True)
    applied_at = Column(DateTime, nullable=True)
    game_start = Column(DateTime, nullable=True)

    # Filled in by the driver.
    backup_path = Column(String(255), nullable=True)
    transcript = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    # The Configupdate the hub sent afterwards, decoded.
    sent_config = Column(JSON, nullable=True)
    # Where a reset under way has got to: [{"stage": ..., "at": iso time}, ...].
    progress = Column(JSON, nullable=True)
    # The id of the PLANETARY run that sent the league its Game Start. Not a
    # declared foreign key: SQLite can only add one by rebuilding the table, and
    # a rebuild risks the one-draft index's WHERE clause.
    processing_run_id = Column(Integer, nullable=True)

    league = relationship("League")


class ProcessingRunFile(Base):
    """Files generated during processing runs (scores, routes, bbsinfo)"""

    __tablename__ = "processing_run_files"
    __table_args__ = (
        # A league's newest BBSINFO and ROUTEINFO, newest first by rowid
        # (game_status._latest_listings). Without it every lookup read the
        # league's every file, bodies and all: 1.7 s a time on prod (#363).
        Index("ix_processing_run_files_league_type", "league_id", "file_type"),
    )

    id = Column(Integer, primary_key=True, index=True)
    processing_run_id = Column(Integer, ForeignKey("processing_runs.id"), nullable=False, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=True, index=True)
    file_type = Column(String(20), nullable=False, index=True)  # "score", "routes", "bbsinfo"
    filename = Column(String(100), nullable=False)  # e.g., "BBSLAND.ANS", "routes.lst"
    file_data = Column(Text, nullable=True)  # Text content (ANSI files)
    file_size = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=utcnow, index=True)

    # Relationships
    processing_run = relationship("ProcessingRun", back_populates="files")
    league = relationship("League")


class SequenceAlert(Base):
    """Alerts for missing packets or sequence gaps"""

    __tablename__ = "sequence_alerts"

    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=False)
    source_bbs_index = Column(String(2), nullable=False)
    dest_bbs_index = Column(String(2), nullable=False)

    # Sequence gap details
    expected_sequence = Column(Integer, nullable=False)
    received_sequence = Column(Integer, nullable=False)
    gap_size = Column(Integer, nullable=False)
    # Which time round the 000-999 numbering this gap was. expected_sequence
    # alone stopped identifying a gap once routes began wrapping; production's
    # busiest has been round six times. Null on rows raised before the detector
    # could see past a single cycle.
    sequence_epoch = Column(Integer, nullable=True)

    # Alert tracking
    detected_at = Column(DateTime, default=utcnow, index=True)
    resolved_at = Column(DateTime, nullable=True)
    is_resolved = Column(Boolean, default=False)

    # Notes
    description = Column(Text, nullable=True)
    resolution_note = Column(Text, nullable=True)


class SystemSettings(Base):
    """System-wide configuration settings"""

    __tablename__ = "system_settings"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(100), unique=True, nullable=False, index=True)
    value = Column(Text, nullable=True)
    description = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


def create_default_admin(db: Session, username: str = "admin", password: str = "admin"):
    """Create default admin user if none exists"""
    existing = db.query(SysopUser).filter(SysopUser.username == username).first()
    if not existing:
        admin = SysopUser(
            username=username,
            email="admin@localhost",
            hashed_password=SysopUser.hash_password(password),
            full_name="System Administrator",
            is_active=True,
            is_superuser=True,
        )
        db.add(admin)
        db.commit()
        return admin
    return existing



class RevokedSession(Base):
    """A console session that was logged out (#411). Its id (the token's sid)
    is refused until the session would have run out anyway, so a renewal
    still in flight when the user logged out can't bring it back."""

    __tablename__ = "revoked_sessions"

    sid = Column(String(64), primary_key=True)
    expires_at = Column(DateTime, nullable=False, index=True)
