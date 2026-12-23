import datetime
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


class Kunde(Base):
    __tablename__ = "kunden"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), unique=True, nullable=False)
    folder_name = Column(String(255), unique=True, nullable=False)
    rechtsform = Column(String(100), nullable=False, default="")
    beschreibung = Column(Text, nullable=False, default="")
    partita_iva = Column(String(50), nullable=False, default="")
    codice_fiscale = Column(String(50), nullable=False, default="")
    regime_contabile = Column(String(100), nullable=False, default="")
    liquidazione_iva = Column(String(100), nullable=False, default="")
    adresse = Column(String(255), nullable=False, default="")
    pec = Column(String(255), nullable=False, default="")
    sdi = Column(String(50), nullable=False, default="")
    iban = Column(String(100), nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=_utcnow)
    updated_at = Column(DateTime, nullable=False, default=_utcnow, onupdate=_utcnow)

    cache_entries = relationship(
        "CacheKonto",
        back_populates="kunde",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    regeln = relationship(
        "KontenRegel",
        back_populates="kunde",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    processed_invoices = relationship(
        "ProcessedInvoice",
        back_populates="kunde",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class CacheKonto(Base):
    __tablename__ = "cache_konten"
    __table_args__ = (
        UniqueConstraint("kunde_id", "supplier", "description", "context", name="uq_cache_konten_key"),
        Index("idx_cache_kunde_supplier", "kunde_id", "supplier"),
        Index("idx_cache_kunde_vat_art", "kunde_id", "supplier_vat", "artikelcode"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    kunde_id = Column(Integer, ForeignKey("kunden.id", ondelete="CASCADE"), nullable=False, index=True)
    supplier = Column(String(255), nullable=False)
    supplier_vat = Column(String(50), nullable=False, default="")
    artikelcode = Column(String(120), nullable=False, default="")
    description = Column(Text, nullable=False)
    context = Column(String(255), nullable=False, default="")
    konto_code = Column(String(120), nullable=False)
    confirmed = Column(Boolean, nullable=False, default=False)
    source = Column(String(32), nullable=False, default="ki")
    model_name = Column(String(120), nullable=False, default="")
    confidence = Column(Integer, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=_utcnow, onupdate=_utcnow)

    kunde = relationship("Kunde", back_populates="cache_entries")


class KontenRegel(Base):
    __tablename__ = "kontenregeln"
    __table_args__ = (
        Index("idx_regeln_kunde_prio", "kunde_id", "prioritaet"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    kunde_id = Column(Integer, ForeignKey("kunden.id", ondelete="CASCADE"), nullable=True, index=True)
    lieferant = Column(String(255), nullable=False, default="")
    suchbegriff = Column(String(255), nullable=False, default="")
    natura_code = Column(String(20), nullable=False, default="")
    richtung = Column(String(10), nullable=False, default="BEIDE")
    fahrzeugtyp = Column(String(64), nullable=False, default="")
    konto_code = Column(String(120), nullable=False)
    prioritaet = Column(Integer, nullable=False, default=50)
    created_at = Column(DateTime, nullable=False, default=_utcnow)

    kunde = relationship("Kunde", back_populates="regeln")


class Fahrzeug(Base):
    __tablename__ = "fahrzeuge"

    id = Column(Integer, primary_key=True, autoincrement=True)
    kennzeichen = Column(String(32), unique=True, nullable=False)
    fahrzeugtyp = Column(String(64), nullable=False, default="UNBEKANNT")
    updated_at = Column(DateTime, nullable=False, default=_utcnow, onupdate=_utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, nullable=False, default=_utcnow, index=True)
    kunde_id = Column(Integer, ForeignKey("kunden.id", ondelete="SET NULL"), nullable=True)
    action = Column(String(64), nullable=False)
    details = Column(Text, nullable=False, default="")


class ProcessedInvoice(Base):
    __tablename__ = "processed_invoices"
    __table_args__ = (
        UniqueConstraint("kunde_id", "sha256", name="uq_processed_invoice_hash"),
        Index("idx_processed_inv_meta", "kunde_id", "supplier_vat", "invoice_number", "invoice_date"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    kunde_id = Column(Integer, ForeignKey("kunden.id", ondelete="CASCADE"), nullable=False, index=True)
    sha256 = Column(String(64), nullable=False)
    supplier_vat = Column(String(50), nullable=False, default="")
    invoice_number = Column(String(120), nullable=False, default="")
    invoice_date = Column(String(32), nullable=False, default="")
    doc_type = Column(String(32), nullable=False, default="")
    total_amount = Column(String(32), nullable=False, default="")
    filename = Column(String(255), nullable=False, default="")
    processed_at = Column(DateTime, nullable=False, default=_utcnow)

    kunde = relationship("Kunde", back_populates="processed_invoices")


class BPointIvaMapping(Base):
    __tablename__ = "bpoint_iva_mappings"
    __table_args__ = (
        UniqueConstraint("mwst_rate", "natura_code", name="uq_bpoint_iva_rate_natura"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    mwst_rate = Column(String(16), nullable=False)
    natura_code = Column(String(20), nullable=False, default="")
    bpoint_code = Column(String(20), nullable=False)
    description = Column(String(255), nullable=False, default="")
