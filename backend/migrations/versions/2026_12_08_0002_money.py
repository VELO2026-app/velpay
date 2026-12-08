"""money: invoices, payments, the journal of statuses, the facts, the feed

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-08

The model of money (DM-256; app/models.py declares the same tables). The
rules live here, in the schema:

* CHECK -- amounts are whole minor units above zero (a fee from zero), a
  currency is three capitals (ISO 4217 letters), an invoice's key, version,
  language and term have the forms of contract 2.2 (``exp`` no later than
  ``iat`` + 94 694 400 s, THREE_YEARS_S), every status and fact type is one of
  the lists of app/models.py, a fact's ``data`` holds exactly the keys of its
  type -- nothing else, nothing about a person (contract 5.1-5.4);
* UNIQUE -- the invoice's key (one key, one invoice: contract 2.5); the
  payment's id is the order's reference at the agent (its primary key);
* the journal is append-only: no UPDATE, no TRUNCATE, a DELETE only once the
  term of keeping of its invoice has passed (TZ 15.2);
* the money fields of a written invoice or payment never change: an UPDATE
  may touch ``status`` and ``status_changed_at`` only; a DELETE only after
  the term; a fact never changes and goes only acknowledged and after the
  term (contract 9.1-9.2);
* every status, from the row's creation on, has its row in the journal --
  checked at COMMIT by a deferred constraint trigger: no transition without
  its journal row, by any path;
* a fact's number is the feed's ``last_seq`` of the same transaction (a
  trigger refuses any other), and the feed's counters only grow, with
  ``acked_up_to <= issued_up_to <= last_seq``.

The term of keeping of an invoice and all its rows runs from the latest
``status_changed_at`` of the invoice and its payments (TZ 15.2; for an
invoice with no payment, its own). Nothing deletes by it yet: the deletion is
a card of its own; the triggers only refuse a deletion before it.

``downgrade`` drops all of it: there is no live payment yet (TZ 15.1), and
the cycle up -> down -> up is the test of this revision.
"""

import re
from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The statements are plain text, no value comes from outside: the lists of
# statuses and types are those of app/models.py, and THREE_YEARS_S
# (94 694 400 s) is written as a number where it bounds a term.

TABLES = """
CREATE TABLE invoices (
    id uuid NOT NULL,
    key text NOT NULL,
    v smallint NOT NULL,
    amount bigint NOT NULL,
    currency text NOT NULL,
    lang text NOT NULL,
    iat bigint NOT NULL,
    exp bigint NOT NULL,
    status text NOT NULL,
    status_changed_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL,
    CONSTRAINT pk_invoices PRIMARY KEY (id),
    CONSTRAINT uq_invoices_key UNIQUE (key),
    CONSTRAINT ck_invoices_key CHECK (key ~ '^[A-Za-z0-9_-]{1,64}$'),
    CONSTRAINT ck_invoices_v CHECK (v = 1),
    CONSTRAINT ck_invoices_amount CHECK (amount > 0),
    CONSTRAINT ck_invoices_currency CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT ck_invoices_lang CHECK (
        lang ~ '^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*$' AND length(lang) <= 35
    ),
    CONSTRAINT ck_invoices_iat CHECK (iat >= 0),
    CONSTRAINT ck_invoices_exp CHECK (exp > iat AND exp - iat <= 94694400),
    CONSTRAINT ck_invoices_status CHECK (
        status IN ('open', 'paid', 'expired', 'refused')
    )
);

CREATE TABLE payments (
    id uuid NOT NULL,
    invoice_id uuid NOT NULL,
    channel text NOT NULL,
    connection text NOT NULL,
    charge bigint NOT NULL,
    fee bigint NOT NULL,
    currency text NOT NULL,
    status text NOT NULL,
    status_changed_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL,
    CONSTRAINT pk_payments PRIMARY KEY (id),
    CONSTRAINT fk_payments_invoice_id FOREIGN KEY (invoice_id)
        REFERENCES invoices (id),
    CONSTRAINT ck_payments_channel CHECK (channel ~ '^[a-z0-9][a-z0-9_-]{0,62}$'),
    CONSTRAINT ck_payments_connection CHECK (connection ~ '^[a-z0-9][a-z0-9_-]{0,62}$'),
    CONSTRAINT ck_payments_charge CHECK (charge > 0),
    CONSTRAINT ck_payments_fee CHECK (fee >= 0),
    CONSTRAINT ck_payments_currency CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT ck_payments_status CHECK (
        status IN ('created', 'pending', 'approved', 'declined', 'cancelled',
                   'expired', 'failed')
    )
);
CREATE INDEX ix_payments_invoice_id ON payments (invoice_id);

CREATE TABLE status_log (
    id bigint GENERATED ALWAYS AS IDENTITY,
    invoice_id uuid NOT NULL,
    payment_id uuid,
    entity text NOT NULL,
    from_status text,
    to_status text NOT NULL,
    at timestamptz NOT NULL,
    CONSTRAINT pk_status_log PRIMARY KEY (id),
    CONSTRAINT fk_status_log_invoice_id FOREIGN KEY (invoice_id)
        REFERENCES invoices (id),
    CONSTRAINT fk_status_log_payment_id FOREIGN KEY (payment_id)
        REFERENCES payments (id),
    CONSTRAINT ck_status_log_entity CHECK (
        (entity = 'invoice' AND payment_id IS NULL
         AND to_status IN ('open', 'paid', 'expired', 'refused')
         AND (from_status IS NULL
              OR from_status IN ('open', 'paid', 'expired', 'refused')))
        OR
        (entity = 'payment' AND payment_id IS NOT NULL
         AND to_status IN ('created', 'pending', 'approved', 'declined',
                          'cancelled', 'expired', 'failed')
         AND (from_status IS NULL
              OR from_status IN ('created', 'pending', 'approved', 'declined',
                                 'cancelled', 'expired', 'failed')))
    )
);
CREATE INDEX ix_status_log_invoice_id ON status_log (invoice_id);
CREATE INDEX ix_status_log_payment_id ON status_log (payment_id);

CREATE TABLE facts (
    id uuid NOT NULL,
    seq bigint NOT NULL,
    kind text NOT NULL,
    type text NOT NULL,
    at timestamptz NOT NULL,
    key text,
    data jsonb NOT NULL,
    CONSTRAINT pk_facts PRIMARY KEY (id),
    CONSTRAINT uq_facts_seq UNIQUE (seq),
    CONSTRAINT fk_facts_key FOREIGN KEY (key) REFERENCES invoices (key),
    CONSTRAINT ck_facts_seq CHECK (seq >= 1),
    CONSTRAINT ck_facts_kind CHECK (kind IN ('invoice', 'profile')),
    CONSTRAINT ck_facts_type CHECK (
        type IN ('invoice.paid', 'invoice.overpaid', 'invoice.attempt_failed',
                 'invoice.expired', 'invoice.refused', 'profile.changed')
        AND split_part(type, '.', 1) = kind
    ),
    CONSTRAINT ck_facts_key CHECK ((kind = 'invoice') = (key IS NOT NULL)),
    CONSTRAINT ck_facts_data CHECK (
        jsonb_typeof(data) = 'object' AND CASE type
        WHEN 'invoice.paid' THEN
            data ?& ARRAY['amount', 'currency']
            AND data - ARRAY['amount', 'currency'] = '{}'::jsonb
            AND jsonb_typeof(data -> 'amount') = 'number'
            AND (data ->> 'amount') ~ '^[1-9][0-9]*$'
            AND (data ->> 'currency') ~ '^[A-Z]{3}$'
        WHEN 'invoice.overpaid' THEN
            data ?& ARRAY['amount', 'currency', 'payment']
            AND data - ARRAY['amount', 'currency', 'payment'] = '{}'::jsonb
            AND jsonb_typeof(data -> 'amount') = 'number'
            AND (data ->> 'amount') ~ '^[1-9][0-9]*$'
            AND (data ->> 'currency') ~ '^[A-Z]{3}$'
            AND jsonb_typeof(data -> 'payment') = 'string'
        WHEN 'invoice.attempt_failed' THEN
            data ? 'code' AND data - 'code' = '{}'::jsonb
            AND jsonb_typeof(data -> 'code') = 'string'
        WHEN 'invoice.refused' THEN
            data ? 'code' AND data - 'code' = '{}'::jsonb
            AND jsonb_typeof(data -> 'code') = 'string'
        WHEN 'invoice.expired' THEN data = '{}'::jsonb
        WHEN 'profile.changed' THEN
            data ?& ARRAY['currency', 'min', 'max', 'external_hosts', 'channels']
            AND data - ARRAY['currency', 'min', 'max', 'external_hosts',
                             'channels'] = '{}'::jsonb
        ELSE false END
    )
);
CREATE INDEX ix_facts_key ON facts (key);

CREATE TABLE feed (
    id boolean NOT NULL,
    last_seq bigint NOT NULL,
    issued_up_to bigint NOT NULL,
    acked_up_to bigint NOT NULL,
    CONSTRAINT pk_feed PRIMARY KEY (id),
    CONSTRAINT ck_feed_id CHECK (id),
    CONSTRAINT ck_feed_order CHECK (
        0 <= acked_up_to AND acked_up_to <= issued_up_to
        AND issued_up_to <= last_seq
    )
);
INSERT INTO feed (id, last_seq, issued_up_to, acked_up_to) VALUES (true, 0, 0, 0);
"""

FUNCTIONS = """
CREATE FUNCTION velpay_kept_until_passed(invoice uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT greatest(
        (SELECT status_changed_at FROM invoices WHERE id = invoice),
        (SELECT max(status_changed_at) FROM payments WHERE invoice_id = invoice)
    ) < now() - interval '94694400 seconds'
$$;

CREATE FUNCTION velpay_refuse() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% of % is refused', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END $$;

CREATE FUNCTION velpay_status_log_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT velpay_kept_until_passed(OLD.invoice_id) THEN
        RAISE EXCEPTION 'DELETE of status_log before the term of keeping'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN OLD;
END $$;

CREATE FUNCTION velpay_money_unchanged() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (to_jsonb(NEW) - ARRAY['status', 'status_changed_at'])
       IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['status', 'status_changed_at']) THEN
        RAISE EXCEPTION 'UPDATE of % may change its status only', TG_TABLE_NAME
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION velpay_money_delete() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    invoice uuid;
BEGIN
    -- each branch reads only the column its table has
    IF TG_TABLE_NAME = 'invoices' THEN
        invoice := OLD.id;
    ELSE
        invoice := OLD.invoice_id;
    END IF;
    IF NOT velpay_kept_until_passed(invoice) THEN
        RAISE EXCEPTION 'DELETE of % before the term of keeping', TG_TABLE_NAME
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN OLD;
END $$;

CREATE FUNCTION velpay_journaled() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    before text := CASE TG_OP WHEN 'INSERT' THEN NULL ELSE OLD.status END;
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.status = OLD.status
       AND NEW.status_changed_at = OLD.status_changed_at THEN
        RETURN NULL;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM status_log
        WHERE entity = TG_ARGV[0]
          AND (CASE TG_ARGV[0] WHEN 'invoice' THEN invoice_id ELSE payment_id END)
              = NEW.id
          AND from_status IS NOT DISTINCT FROM before
          AND to_status = NEW.status
          AND at = NEW.status_changed_at
    ) THEN
        RAISE EXCEPTION 'no journal row for % % -> % of %',
            TG_ARGV[0], coalesce(before, '(new)'), NEW.status, NEW.id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION velpay_fact_number() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.seq IS DISTINCT FROM (SELECT last_seq FROM feed) THEN
        RAISE EXCEPTION 'a fact is numbered by UPDATE feed ... RETURNING last_seq'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION velpay_fact_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.seq > (SELECT acked_up_to FROM feed) THEN
        RAISE EXCEPTION 'DELETE of an unacknowledged fact'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF (OLD.key IS NULL AND OLD.at >= now() - interval '94694400 seconds')
       OR (OLD.key IS NOT NULL AND NOT velpay_kept_until_passed(
               (SELECT id FROM invoices WHERE key = OLD.key))) THEN
        RAISE EXCEPTION 'DELETE of facts before the term of keeping'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN OLD;
END $$;

CREATE FUNCTION velpay_feed_grows() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.last_seq < OLD.last_seq
       OR NEW.issued_up_to < OLD.issued_up_to
       OR NEW.acked_up_to < OLD.acked_up_to THEN
        RAISE EXCEPTION 'the counters of feed only grow'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
"""

TRIGGERS = """
CREATE TRIGGER status_log_no_update BEFORE UPDATE ON status_log
    FOR EACH ROW EXECUTE FUNCTION velpay_refuse();
CREATE TRIGGER status_log_delete BEFORE DELETE ON status_log
    FOR EACH ROW EXECUTE FUNCTION velpay_status_log_delete();
CREATE TRIGGER status_log_no_truncate BEFORE TRUNCATE ON status_log
    FOR EACH STATEMENT EXECUTE FUNCTION velpay_refuse();

CREATE TRIGGER invoices_money_unchanged BEFORE UPDATE ON invoices
    FOR EACH ROW EXECUTE FUNCTION velpay_money_unchanged();
CREATE TRIGGER invoices_delete BEFORE DELETE ON invoices
    FOR EACH ROW EXECUTE FUNCTION velpay_money_delete();
CREATE TRIGGER invoices_no_truncate BEFORE TRUNCATE ON invoices
    FOR EACH STATEMENT EXECUTE FUNCTION velpay_refuse();
CREATE CONSTRAINT TRIGGER invoices_journaled
    AFTER INSERT OR UPDATE OF status, status_changed_at ON invoices
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION velpay_journaled('invoice');

CREATE TRIGGER payments_money_unchanged BEFORE UPDATE ON payments
    FOR EACH ROW EXECUTE FUNCTION velpay_money_unchanged();
CREATE TRIGGER payments_delete BEFORE DELETE ON payments
    FOR EACH ROW EXECUTE FUNCTION velpay_money_delete();
CREATE TRIGGER payments_no_truncate BEFORE TRUNCATE ON payments
    FOR EACH STATEMENT EXECUTE FUNCTION velpay_refuse();
CREATE CONSTRAINT TRIGGER payments_journaled
    AFTER INSERT OR UPDATE OF status, status_changed_at ON payments
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION velpay_journaled('payment');

CREATE TRIGGER facts_number BEFORE INSERT ON facts
    FOR EACH ROW EXECUTE FUNCTION velpay_fact_number();
CREATE TRIGGER facts_no_update BEFORE UPDATE ON facts
    FOR EACH ROW EXECUTE FUNCTION velpay_refuse();
CREATE TRIGGER facts_delete BEFORE DELETE ON facts
    FOR EACH ROW EXECUTE FUNCTION velpay_fact_delete();
CREATE TRIGGER facts_no_truncate BEFORE TRUNCATE ON facts
    FOR EACH STATEMENT EXECUTE FUNCTION velpay_refuse();

CREATE TRIGGER feed_grows BEFORE UPDATE ON feed
    FOR EACH ROW EXECUTE FUNCTION velpay_feed_grows();
CREATE TRIGGER feed_no_delete BEFORE DELETE ON feed
    FOR EACH ROW EXECUTE FUNCTION velpay_refuse();
CREATE TRIGGER feed_no_truncate BEFORE TRUNCATE ON feed
    FOR EACH STATEMENT EXECUTE FUNCTION velpay_refuse();
"""

DROP = """
DROP TABLE facts;
DROP TABLE status_log;
DROP TABLE payments;
DROP TABLE invoices;
DROP TABLE feed;
DROP FUNCTION velpay_feed_grows();
DROP FUNCTION velpay_fact_delete();
DROP FUNCTION velpay_fact_number();
DROP FUNCTION velpay_journaled();
DROP FUNCTION velpay_money_delete();
DROP FUNCTION velpay_money_unchanged();
DROP FUNCTION velpay_status_log_delete();
DROP FUNCTION velpay_refuse();
DROP FUNCTION velpay_kept_until_passed(uuid);
"""


def statements(block: str) -> list[str]:
    """The statements of ``block``, one per ``op.execute``: asyncpg prepares
    each and refuses several in one. A statement starts a line with CREATE,
    INSERT or DROP; nothing inside a function's body does."""
    parts = re.split(r";\n(?=\n*(?:CREATE|INSERT|DROP)\b)", block.strip())
    return [part.strip().removesuffix(";") for part in parts if part.strip()]


def upgrade() -> None:
    for statement in statements(TABLES + FUNCTIONS + TRIGGERS):
        op.execute(statement)


def downgrade() -> None:
    for statement in statements(DROP):
        op.execute(statement)
