"""Guided MongoDB operations using exact equality and Extended JSON."""

import json

from bson import json_util
from bson.code import Code
from bson.regex import Regex
from pymongo import MongoClient

from .common import ident, number, require, table


def run(t, op, d):
    with MongoClient(
        t.host,
        t.port,
        username=t.env["MONGO_INITDB_ROOT_USERNAME"],
        password=t.env["MONGO_INITDB_ROOT_PASSWORD"],
        authSource="admin",
        directConnection=True,
        timeoutMS=6000,
        serverSelectionTimeoutMS=4000,
    ) as client:
        return operate(client, op, d)


def payload(raw):
    value = json_util.loads(raw)

    def check(v):
        require(not isinstance(v, (Code, Regex)), "Use literal values for document fields.")
        if isinstance(v, dict):
            require(
                all(k and not k.startswith("$") and "." not in k for k in v),
                "Use plain document fields.",
            )
            for item in v.values():
                check(item)
        if isinstance(v, list):
            for item in v:
                check(item)

    check(value)
    require(isinstance(value, dict) and value)
    return value


def operate(client, op, d):
    if op == "overview":
        status = client.admin.command("serverStatus")
        return table(
            [
                dict(
                    version=status["version"],
                    connections=status["connections"]["current"],
                    uptime=status["uptime"],
                )
            ]
        )
    if op == "databases":
        return table(
            [dict(name=x["name"], bytes=x.get("sizeOnDisk")) for x in client.list_databases()]
        )
    name = ident(d["database"])
    require(name.lower() not in {"admin", "local", "config"}, "System databases are protected.")
    db = client[name]
    if op == "collections":
        return table(
            [
                {k: s.get(k) for k in ("ns", "count", "size", "totalIndexSize")} | {"name": coll}
                for coll in db.list_collection_names()[:50]
                if not coll.startswith("system.")
                for s in [db.command("collStats", coll)]
            ]
        )
    if op == "users":
        return table(
            [{"user": u["user"], "roles": u["roles"]} for u in db.command("usersInfo", 1)["users"]]
        )
    if op == "drop_database":
        client.drop_database(name)
    elif op in {"add_user", "password", "drop_user", "role"}:
        user = ident(d["user"])
        params = {}
        if op in {"add_user", "password"}:
            require(len(d["password"]) >= 12)
            params["pwd"] = d["password"]
        if op in {"add_user", "role"}:
            require(d["role"] in {"read", "readWrite", "dbAdmin"})
            params["roles"] = [d["role"]]
        db.command(
            {"add_user": "createUser", "drop_user": "dropUser"}.get(op, "updateUser"),
            user,
            **params,
        )
    else:
        coll = ident(d["collection"])
        collection = db[coll]
        if op == "create_database":
            db.create_collection(coll)
        elif op == "drop_collection":
            require(
                len(db.list_collection_names()) > 1, "Use Drop database for the final collection."
            )
            db.drop_collection(coll)
        elif op == "indexes":
            return table(
                [
                    {"name": x["name"], "columns": dict(x["key"]), "unique": x.get("unique", False)}
                    for x in collection.list_indexes()
                ]
            )
        elif op == "add_index":
            collection.create_index(ident(d["column"]), unique=d.get("unique") == "yes")
        elif op == "drop_index":
            require(d["index"] != "_id_")
            collection.drop_index(ident(d["index"]))
        elif op == "rows":
            query = payload(d["filter"]) if d.get("filter") else {}
            offset = number(d.get("offset", 0))
            rows = list(collection.find(query).sort("_id", 1).skip(offset).limit(51))
            return table(
                json.loads(json_util.dumps(rows[:50])),
                primary=["_id"],
                next=str(offset + 50) if len(rows) > 50 else "",
            )
        else:
            require(coll in db.list_collection_names(), "Select an existing collection.")
            if op == "insert":
                collection.insert_one(payload(d["values"]))
            else:
                query = payload(d["identity"])
                require(
                    set(query) == {"_id"}
                    and not isinstance(query["_id"], (list, dict))
                    and not hasattr(query["_id"], "pattern")
                )
                if op == "delete":
                    collection.delete_one(query)
                elif op == "edit":
                    collection.replace_one(query, payload(d["values"]))
    return {"message": "Operation completed."}
