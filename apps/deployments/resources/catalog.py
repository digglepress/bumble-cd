"""Versioned definitions shared by deployment, provisioning and the React catalog."""

from dataclasses import dataclass

from apps.deployments.database_templates import DATABASE_TEMPLATES

SQL = ("postgres", "mysql", "mariadb")
CACHE = ("redis", "valkey", "keydb", "dragonfly")
STORES = ("silo", "garage")


@dataclass(frozen=True)
class Template:
    name: str
    image: str
    port: int
    path: str
    description: str
    site: str
    docs: str
    manager: str = ""
    databases: tuple[str, ...] = ()
    settings: tuple[str, ...] = ()
    health: str = ""
    revision: int = 1
    updated: str = "2026-12-16"

    @property
    def category(self):
        return (
            "Services"
            if not self.manager
            else "Object Storage"
            if self.manager == "storage"
            else "Databases"
        )

    def public(self, key, *, outdated=False):
        return dict(
            key=key,
            name=self.name,
            image=self.image,
            version=self.image.split(":")[-1],
            category=self.category,
            website="https://" + self.site,
            docs="https://" + self.docs,
            description=self.description,
            revision=self.revision,
            updated=self.updated,
            manager=self.manager,
            databases=self.databases,
            settings=self.settings,
            path=self.path,
            port=self.port,
            health=self.health,
            outdated=outdated,
        )


LINKS = {
    "postgres": ("postgresql.org", "postgresql.org/docs/"),
    "mysql": ("mysql.com", "dev.mysql.com/doc/"),
    "mariadb": ("mariadb.org", "mariadb.com/docs/"),
    "redis": ("redis.io", "redis.io/docs/latest/"),
    "valkey": ("valkey.io", "valkey.io/topics/"),
    "keydb": ("keydb.dev", "docs.keydb.dev/"),
    "dragonfly": ("dragonflydb.io", "dragonflydb.io/docs/"),
    "mongodb": ("mongodb.com", "mongodb.com/docs/"),
    "clickhouse": ("clickhouse.com", "clickhouse.com/docs/"),
}
TEMPLATES = {
    key: Template(
        t.name,
        t.image,
        t.port,
        t.data_path,
        t.description,
        *LINKS[key],
        "sql" if key in SQL else "redis" if key in CACHE else key,
        health=t.healthcheck,
    )
    for key, t in DATABASE_TEMPLATES.items()
}
TEMPLATES.update(
    {
        "silo": Template(
            "SILO",
            "pgsty/silo:RELEASE.2026-12-07T07-00-00Z",
            9000,
            "/data",
            "S3 object storage built on the MinIO community server.",
            "silo.pgsty.com",
            "silo.pgsty.com/operations/deployments/",
            "storage",
            health="silo healthcheck ready",
        ),
        "garage": Template(
            "Garage",
            "dxflrs/garage:v2.6.0",
            3900,
            "/var/lib/garage",
            "Lightweight object storage with S3 access.",
            "garagehq.deuxfleurs.fr",
            "garagehq.deuxfleurs.fr/documentation/quick-start/",
            "storage",
        ),
        "uptime-kuma": Template(
            "Uptime Kuma",
            "louislam/uptime-kuma:2",
            3001,
            "/app/data",
            "Monitor uptime and publish status pages.",
            "uptime.kuma.pet",
            "github.com/louislam/uptime-kuma/wiki",
            databases=("sqlite", "mariadb"),
            settings=("TZ",),
        ),
        "n8n": Template(
            "n8n",
            "n8nio/n8n:2.21.0",
            5678,
            "/home/node/.n8n",
            "Automate workflows between applications.",
            "n8n.io",
            "docs.n8n.io",
            databases=("sqlite", "postgres"),
            settings=("GENERIC_TIMEZONE", "WEBHOOK_URL"),
        ),
        "grafana": Template(
            "Grafana",
            "grafana/grafana:13.0.2",
            3000,
            "/var/lib/grafana",
            "Build dashboards and alerts for your metrics.",
            "grafana.com",
            "grafana.com/docs/grafana/latest/",
            databases=("sqlite", "postgres", "mysql"),
            settings=("GF_SECURITY_ADMIN_USER", "GF_SECURITY_ADMIN_PASSWORD"),
        ),
        "gitea": Template(
            "Gitea",
            "gitea/gitea:1.26.2",
            3000,
            "/data",
            "Host Git repositories, issues and pull requests.",
            "gitea.com",
            "docs.gitea.com",
            databases=("sqlite", *SQL),
            settings=("GITEA__server__ROOT_URL", "GITEA__DEFAULT__APP_NAME"),
        ),
        "wordpress": Template(
            "WordPress",
            "wordpress:7.0-apache",
            80,
            "/var/www/html",
            "Publish a website or blog using an existing database.",
            "wordpress.org",
            "wordpress.org/documentation/",
            databases=("mysql", "mariadb"),
            settings=("WORDPRESS_TABLE_PREFIX",),
        ),
    }
)


def connection_variables(key, engine, host, port, name, user, password):
    if key == "wordpress":
        return dict(
            WORDPRESS_DB_HOST=f"{host}:{port}",
            WORDPRESS_DB_NAME=name,
            WORDPRESS_DB_USER=user,
            WORDPRESS_DB_PASSWORD=password,
        )
    if key == "n8n":
        return dict(
            DB_TYPE="postgresdb",
            DB_POSTGRESDB_HOST=host,
            DB_POSTGRESDB_PORT=str(port),
            DB_POSTGRESDB_DATABASE=name,
            DB_POSTGRESDB_USER=user,
            DB_POSTGRESDB_PASSWORD=password,
        )
    if key == "uptime-kuma":
        return dict(
            UPTIME_KUMA_DB_TYPE="mariadb",
            UPTIME_KUMA_DB_HOSTNAME=host,
            UPTIME_KUMA_DB_PORT=str(port),
            UPTIME_KUMA_DB_NAME=name,
            UPTIME_KUMA_DB_USERNAME=user,
            UPTIME_KUMA_DB_PASSWORD=password,
        )
    if key == "grafana":
        return dict(
            GF_DATABASE_TYPE=engine,
            GF_DATABASE_HOST=f"{host}:{port}",
            GF_DATABASE_NAME=name,
            GF_DATABASE_USER=user,
            GF_DATABASE_PASSWORD=password,
        )
    return dict(
        GITEA__database__DB_TYPE="postgres" if engine == "postgres" else "mysql",
        GITEA__database__HOST=f"{host}:{port}",
        GITEA__database__NAME=name,
        GITEA__database__USER=user,
        GITEA__database__PASSWD=password,
    )
