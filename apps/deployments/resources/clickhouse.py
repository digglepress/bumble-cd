"""Native, bounded ClickHouse queries and typed inserts."""

from clickhouse_driver import Client

from .common import document, ident, number, require, table


def run(t, op, d):
    user = t.env["CLICKHOUSE_USER"]
    client = Client(
        host=t.host,
        port=t.port,
        user=user,
        password=t.env["CLICKHOUSE_PASSWORD"],
        connect_timeout=4,
        send_receive_timeout=8,
        settings={"max_execution_time": 6, "max_result_bytes": 2000000},
    )
    try:
        return operate(client, user, t.env["CLICKHOUSE_DB"], op, d)
    finally:
        client.disconnect()


def operate(client, user, initial, op, d):
    def read(sql, params=None):
        rows, meta = client.execute(sql, params, with_column_types=True)
        return [dict(zip((c[0] for c in meta), row, strict=True)) for row in rows]

    queries = {
        "overview": "SELECT version() AS version, sum(bytes_on_disk) AS bytes, sum(rows) AS rows FROM system.parts WHERE active",
        "activity": "SELECT user,elapsed,read_rows,written_rows,memory_usage FROM system.processes LIMIT 100",
        "databases": "SELECT name,engine FROM system.databases ORDER BY name LIMIT 100",
        "users": "SELECT name,storage FROM system.users LIMIT 100",
        "roles": "SELECT name FROM system.roles LIMIT 100",
    }
    if op in queries:
        return table(read(queries[op]))
    db = ident(d.get("database") or initial)
    require(db.lower() not in {"default", "system", "information_schema"})

    def q(s):
        return chr(96) + ident(s) + chr(96)

    def change(sql, params=None):
        client.execute(sql, params)
        return {"message": "Operation submitted."}

    if op == "tables":
        return table(
            read(
                "SELECT name,engine,total_rows,total_bytes FROM system.tables WHERE database=%(db)s LIMIT 100",
                {"db": db},
            )
        )
    if op == "create_database":
        return change("CREATE DATABASE " + q(db))
    if op == "drop_database":
        require(db != initial)
        return change("DROP DATABASE " + q(db))
    if op in {"add_role", "drop_role"}:
        return change(("CREATE" if op == "add_role" else "DROP") + " ROLE " + q(d["role"]))
    if op in {"add_user", "password", "drop_user", "grant", "revoke", "assign_role", "remove_role"}:
        account = ident(d["user"])
        require(account not in {user, "default"})
        if op == "drop_user":
            return change("DROP USER " + q(account))
        if op in {"add_user", "password"}:
            require(len(d["password"]) >= 12)
            return change(
                ("CREATE" if op == "add_user" else "ALTER")
                + " USER "
                + q(account)
                + " IDENTIFIED WITH sha256_password BY %(pwd)s",
                {"pwd": d["password"]},
            )
        grant = op in {"grant", "assign_role"}
        if op in {"assign_role", "remove_role"}:
            right = q(d["role"])
        else:
            require(d["privilege"] in {"SELECT", "INSERT", "ALTER UPDATE", "ALTER DELETE"})
            right = (
                d["privilege"] + " ON " + q(db) + "." + (q(d["table"]) if d.get("table") else "*")
            )
        return change(
            ("GRANT " if grant else "REVOKE ")
            + right
            + (" TO " if grant else " FROM ")
            + q(account)
        )
    rel = q(db) + "." + q(d["table"])
    if op == "structure":
        return table(read("DESCRIBE TABLE " + rel))
    if op == "rows":
        offset = number(d.get("offset", 0))
        field = d.get("column")
        where = " WHERE position(toString(" + q(field) + "),%(value)s)>0" if field else ""
        rows = read(
            f"SELECT * FROM {rel}{where} ORDER BY ALL LIMIT 51 OFFSET {offset}",
            {"value": d.get("search", "")},
        )
        return table(rows[:50], next=str(offset + 50) if len(rows) > 50 else "")
    if op == "insert":
        values = document(d["values"])
        return change(
            "INSERT INTO " + rel + " (" + ",".join(map(q, values)) + ") VALUES",
            [list(values.values())],
        )
    require(op in {"edit", "delete"})
    # ClickHouse sorting keys are not unique. Mutations explicitly target all matches.
    predicate = document(d["identity"])
    params = {f"k{i}": v for i, v in enumerate(predicate.values())}
    where = " AND ".join(q(k) + f"=%(k{i})s" for i, k in enumerate(predicate))
    require(
        read("SELECT count() AS n FROM " + rel + " WHERE " + where, params)[0]["n"] == 1,
        "Select exactly one matching record.",
    )
    action = "DELETE"
    if op == "edit":
        values = document(d["values"])
        params.update({f"v{i}": v for i, v in enumerate(values.values())})
        action = "UPDATE " + ",".join(q(k) + f"=%(v{i})s" for i, k in enumerate(values))
    return change(f"ALTER TABLE {rel} {action} WHERE {where}", params)
