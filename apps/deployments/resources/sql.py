"""Guided SQL operations. No client-supplied expressions, predicates or statements."""

from contextlib import closing, contextmanager

import psycopg
import pymysql
from rest_framework.exceptions import ValidationError

from apps.deployments.database_templates import DATABASE_TEMPLATES

from .common import SYSTEM, document, ident, number, require, table, target

RIGHTS = {"SELECT", "INSERT", "DELETE", "UPDATE", "ALL"}


@contextmanager
def connect(t, db, login=None):
    template = DATABASE_TEMPLATES[t.key]
    user, password = login or (
        ("root", t.env[template.root_key])
        if template.root_key
        else (t.env[template.username_key], t.env[template.password_key])
    )
    options = dict(
        host=t.host, port=t.port, user=user, password=password, connect_timeout=4, autocommit=True
    )
    if t.key == "postgres":
        conn = psycopg.connect(
            dbname=db,
            options="-c statement_timeout=5000 -c lock_timeout=3000 -c search_path=pg_catalog",
            **options,
        )
    else:
        conn = pymysql.connect(database=db, read_timeout=6, write_timeout=6, **options)
    with closing(conn), conn.cursor() as cursor:
        yield cursor


def verify_dependency(app, data):
    try:
        with connect(
            target(app), ident(data["database"]), (data["username"], data["password"])
        ) as cursor:
            cursor.execute("SELECT 1")
    except Exception as exc:
        raise ValidationError("Check database availability, name and account credentials.") from exc


def run(t, op, d):
    pg = t.key == "postgres"
    template = DATABASE_TEMPLATES[t.key]
    default = t.env[template.database_key]
    name = d.get("database") or default
    if op not in {"overview", "databases", "users"}:
        ident(name)
        require(name.lower() not in SYSTEM, "System databases are protected.")
    quote = '"' if pg else chr(96)

    def q(value):
        return quote + ident(value) + quote

    maintenance = op in {
        "overview",
        "databases",
        "create_database",
        "drop_database",
        "users",
        "add_user",
        "password",
        "drop_user",
    }
    with connect(t, ("postgres" if pg else None) if maintenance else name) as cur:

        def query(sql, args=None):
            cur.execute(sql, args)
            columns = [c[0] for c in cur.description]
            return [dict(zip(columns, row, strict=True)) for row in cur.fetchmany(101)]

        def change(sql, args=None):
            cur.execute(sql, args)
            return {"message": "Operation completed."}

        if op == "overview":
            return table(
                query(
                    "SELECT version() AS version, (SELECT count(*) FROM pg_stat_activity) AS connections"
                    if pg
                    else "SELECT VERSION() AS version,(SELECT COUNT(*) FROM information_schema.processlist) AS connections"
                )
            )
        if op == "databases":
            return table(
                query(
                    "SELECT datname AS name,pg_database_size(datname) AS bytes FROM pg_database WHERE NOT datistemplate ORDER BY 1"
                    if pg
                    else "SELECT s.schema_name AS name, COALESCE(SUM(t.data_length+t.index_length),0) AS bytes FROM information_schema.schemata s LEFT JOIN information_schema.tables t ON t.table_schema=s.schema_name GROUP BY s.schema_name ORDER BY 1"
                )
            )
        if op == "create_database":
            return change("CREATE DATABASE " + q(name))
        if op == "drop_database":
            require(
                name.lower() != default.lower() and not t.app.consumers.exists(),
                "The initial database and linked databases are protected.",
            )
            require(
                not t.app.backup_schedules.filter(database_name=name).exists(),
                "Remove this schedule first.",
            )
            return change("DROP DATABASE " + q(name))
        if op == "users":
            return table(
                query(
                    "SELECT rolname AS name,rolcanlogin AS login FROM pg_roles WHERE rolname NOT LIKE 'pg_%' ORDER BY 1"
                    if pg
                    else "SELECT User AS name,Host AS host FROM mysql.user ORDER BY 1"
                )
            )
        schema = ident(d.get("schema") or "public") if pg else name
        require(schema.lower() not in SYSTEM and not schema.lower().startswith("pg_"))
        rel = d.get("table")

        def relation():
            return q(schema) + "." + q(rel)

        if op in {"add_user", "password", "drop_user", "grant", "revoke"}:
            user = ident(d["user"])
            require(
                user.lower()
                not in {"root", "postgres", "mysql", t.env[template.username_key].lower()}
                and not user.lower().startswith("pg_"),
                "Protected user.",
            )
            account = q(user) if pg else "'" + user + "'@'%'"
            if pg:
                require(
                    not query(
                        "SELECT 1 FROM pg_roles WHERE rolname=%s AND (rolsuper OR rolcreaterole OR rolreplication)",
                        (user,),
                    ),
                    "Protected user.",
                )
            if op == "drop_user":
                return change("DROP USER " + account)
            if op in {"add_user", "password"}:
                require(len(d["password"]) >= 12, "Use a password of at least 12 characters.")
                action = "CREATE" if op == "add_user" else "ALTER"
                if pg:
                    return change(
                        f"{action} USER {account} PASSWORD "
                        + psycopg.sql.Literal(d["password"]).as_string(cur)
                    )
                return change(
                    f"{action} USER {account.replace('%', '%%')} IDENTIFIED BY %s", (d["password"],)
                )
            right = d["privilege"]
            require(right in RIGHTS or (pg and right in {"CONNECT", "USAGE"}))
            keyword = "TO" if op == "grant" else "FROM"
            scope = (
                relation()
                if rel
                else ("ALL TABLES IN SCHEMA " + q(schema) if pg else q(name) + ".*")
            )
            if pg and right == "USAGE":
                scope = "SCHEMA " + q(schema)
            elif pg and right == "CONNECT":
                scope = "DATABASE " + q(name)
            return change(f"{op.upper()} {right} ON {scope} {keyword} {account}")

        if op == "tables":
            return table(
                query(
                    "SELECT table_schema AS schema_name,table_name AS name,table_type AS kind FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog','information_schema') ORDER BY 1,2"
                    if pg
                    else "SELECT table_schema AS schema_name,table_name AS name,table_type AS kind FROM information_schema.tables WHERE table_schema=%s ORDER BY 2",
                    None if pg else (name,),
                )
            )
        pair = (schema, ident(rel))
        if op == "structure":
            columns = query(
                "SELECT column_name AS name,data_type AS type,is_nullable AS nullable,column_default AS default_value FROM information_schema.columns WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position",
                pair,
            )
            indexes = query(
                "SELECT indexname AS name,indexdef AS definition FROM pg_indexes WHERE schemaname=%s AND tablename=%s"
                if pg
                else "SELECT index_name AS name,column_name AS definition FROM information_schema.statistics WHERE table_schema=%s AND table_name=%s",
                pair,
            )
            refs = query(
                "SELECT conname AS name, pg_get_constraintdef(c.oid) AS definition FROM pg_constraint c JOIN pg_class r ON c.conrelid=r.oid JOIN pg_namespace s ON r.relnamespace=s.oid WHERE s.nspname=%s AND r.relname=%s AND c.contype='f'"
                if pg
                else "SELECT column_name AS name,referenced_table_name AS definition FROM information_schema.key_column_usage WHERE table_schema=%s AND table_name=%s AND referenced_table_name IS NOT NULL",
                pair,
            )
            return table(
                [
                    *columns,
                    *[dict(row, kind="Index") for row in indexes],
                    *[dict(row, kind="Relationship") for row in refs],
                ]
            )
        keys = query(
            "SELECT k.column_name AS name FROM information_schema.key_column_usage k JOIN information_schema.table_constraints c ON c.table_schema=k.table_schema AND c.table_name=k.table_name AND c.constraint_name=k.constraint_name WHERE k.table_schema=%s AND k.table_name=%s AND c.constraint_type='PRIMARY KEY' ORDER BY k.ordinal_position",
            pair,
        )
        pk = [item["name"] for item in keys]
        if op == "rows":
            field = d.get("column")
            where = (
                (" WHERE CAST(" + q(field) + (" AS TEXT)" if pg else " AS CHAR)") + " LIKE %s")
                if field
                else ""
            )
            args = ("%" + d.get("search", "") + "%",) if field else None
            order = [d["sort"]] if d.get("sort") else pk
            order_by = " ORDER BY " + ",".join(map(q, order)) if order else ""
            offset = number(d.get("offset", 0))
            rows = query(
                f"SELECT * FROM {relation()}{where}{order_by} LIMIT 51 OFFSET {offset}", args
            )
            return table(rows[:50], primary=pk, next=str(offset + 50) if len(rows) > 50 else "")
        if op in {"insert", "edit"}:
            data = document(d["values"])
            if op == "insert":
                return change(
                    f"INSERT INTO {relation()} ("
                    + ",".join(map(q, data))
                    + ") VALUES ("
                    + ",".join(["%s"] * len(data))
                    + ")",
                    tuple(data.values()),
                )
        identity = document(d["identity"])
        require(pk and set(identity) == set(pk), "Supply the complete primary key for this record.")
        where = " WHERE " + " AND ".join(q(k) + "=%s" for k in pk)
        args = tuple(identity[k] for k in pk)
        if op == "delete":
            return change("DELETE FROM " + relation() + where, args)
        require(op == "edit")
        return change(
            "UPDATE " + relation() + " SET " + ",".join(q(k) + "=%s" for k in data) + where,
            (*data.values(), *args),
        )
