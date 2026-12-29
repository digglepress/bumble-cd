"""Issue and revoke automation API tokens.

    python manage.py create_api_token --name ci --scope read --scope deploy

The raw token is printed once. Store it in the CI secret store, not in Git.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from apps.core.models import APIToken


class Command(BaseCommand):
    help = "Create, list or revoke scoped API tokens."

    def add_arguments(self, parser):
        parser.add_argument("--name", help="Human-readable token name.")
        parser.add_argument(
            "--scope",
            action="append",
            choices=[choice.value for choice in APIToken.Scope],
            help="Repeatable. Defaults to 'read'.",
        )
        parser.add_argument("--list", action="store_true", help="List tokens.")
        parser.add_argument("--plan", type=int, help="Authorize only this pending Stack plan ID.")
        parser.add_argument("--service", type=int, action="append", help="Restrict access to this service ID. Repeatable.")
        parser.add_argument("--revoke", metavar="PREFIX", help="Disable a token by prefix.")

    def handle(self, *args, **options):
        if options["list"]:
            for token in APIToken.objects.all():
                state = "active" if token.active else "disabled"
                self.stdout.write(
                    f"{token.prefix}  {token.name:<24} {state:<8} "
                    f"{','.join(token.scopes)}  last_used={token.last_used_at or 'never'}"
                )
            return

        if options["revoke"]:
            updated = APIToken.objects.filter(prefix=options["revoke"]).update(active=False)
            if not updated:
                raise CommandError(f"No token with prefix {options['revoke']!r}.")
            self.stdout.write(self.style.SUCCESS(f"Revoked {updated} token(s)."))
            return

        if not options["name"]:
            raise CommandError("--name is required (or use --list/--revoke).")
        from apps.deployments.models import Application, FleetPlan

        ids = set(options["service"] or [])
        scopes = options["scope"] or ["read"]
        if "apply-plan" in scopes or options["plan"] is not None:
            if ids or scopes != ["apply-plan"] or not options["plan"]:
                raise CommandError("Use --scope apply-plan --plan ID alone for a reviewed Stack plan.")
            if not FleetPlan.objects.filter(pk=options["plan"], applied_at=None).exists():
                raise CommandError("Choose an existing pending Stack plan.")
            scopes.append(f"plan:{options['plan']}")
        if ids and "cluster" in scopes:
            raise CommandError("Cluster status is installation-wide. Issue a separate token without --service.")
        if ids and Application.objects.filter(pk__in=ids).count() != len(ids):
            raise CommandError("Choose existing service IDs.")
        if not ids and set(scopes).intersection({"signal", "logs", "scale"}):
            raise CommandError("Use --service to restrict this scope to specific services.")
        token, raw = APIToken.issue(options["name"], scopes + [f"service:{pk}" for pk in ids])
        self.stdout.write(self.style.SUCCESS("API token created. It will not be shown again."))
        self.stdout.write(f"name:   {token.name}")
        self.stdout.write(f"scopes: {', '.join(token.scopes)}")
        self.stdout.write(f"token:  {raw}")
