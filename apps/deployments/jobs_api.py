"""Service-scoped management of isolated jobs and their output."""

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.urls import path
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response

from apps.core import audit

from .jobs import applied, authorized, cron_match, enqueue
from .models import Application, ServiceJob
from .scheduling import PolicyError, lock_scope
from .ui_api import SessionView


class Definition(serializers.Serializer):
    name = serializers.RegexField(r"^[a-z0-9]+(?:-[a-z0-9]+)*\Z", max_length=60)
    command = serializers.CharField(max_length=4096, trim_whitespace=False)
    schedule = serializers.CharField(max_length=100, allow_blank=True)
    timeout = serializers.IntegerField(min_value=10, max_value=86400)

    def validate_command(self, value):
        if not value.strip():
            raise serializers.ValidationError("Enter a shell command.")
        return value

    def validate_schedule(self, value):
        if value:
            try:
                cron_match(value)
            except ValueError as exc:
                raise serializers.ValidationError(str(exc)) from exc
        return " ".join(value.split())


class Jobs(SessionView):
    def application(self, request, pk):
        if not authorized(request.user):
            self.permission_denied(request)
        return get_object_or_404(Application, pk=pk, database_engine="", template_key="")

    def get(self, request, pk, run_id=None):
        app = self.application(request, pk)
        if run_id:
            run = get_object_or_404(app.job_runs, pk=run_id)
            return Response({"output": run.output, "command": run.command})
        try:
            deployment = applied(app).pk
            blocked = ""
        except PolicyError as exc:
            deployment, blocked = None, str(exc)
        runs = app.job_runs.values(
            "id",
            "name",
            "job_id",
            "deployment_id",
            "state",
            "created_at",
            "finished_at",
            "scheduled_for",
            "exit_code",
            "cancel_requested",
            "message",
            "actor__username",
        )
        return Response(
            {
                "name": app.slug,
                "blocked": blocked,
                "deployment": deployment,
                "jobs": list(
                    app.jobs.order_by("name").values(
                        "id",
                        "name",
                        "command",
                        "schedule",
                        "timeout",
                        "revision",
                        "enabled",
                    )
                ),
                "runs": [*runs.filter(finished_at=None), *runs.exclude(finished_at=None)[:50]],
            }
        )

    def post(self, request, pk):
        app = self.application(request, pk)
        data = request.data
        if not isinstance(data, dict):
            return Response({"detail": "Expected a job action."}, status=400)
        action = data.get("action")
        if action not in ("create", "update", "pause", "resume", "run", "cancel", "delete"):
            return Response({"detail": "Unknown job action."}, status=400)
        if action != "create" and (type(data.get("id")) is not int or not 0 < data["id"] < 2**63):
            return Response({"detail": "Select a job or run."}, status=400)
        if action in ("create", "update"):
            form = Definition(data=data)
            if not form.is_valid():
                return Response({"detail": str(next(iter(form.errors.values()))[0])}, status=400)
        try:
            with transaction.atomic():
                scope = lock_scope(app.scope_id)
                if action == "cancel":
                    run = get_object_or_404(app.job_runs, pk=data["id"])
                    if (
                        not app.job_runs.filter(pk=run.pk, finished_at=None)
                        .exclude(state="cleaning")
                        .update(cancel_requested=True)
                    ):
                        raise PolicyError("This run has already finished.")
                    audit.record(request, "service.job.cancel", target=app, detail={"run": run.pk})
                    return Response({"message": "Cancellation requested."})
                if action == "create":
                    job = ServiceJob(application=app)
                else:
                    job = get_object_or_404(app.jobs.select_for_update(), pk=data["id"])
                    if job.revision != data.get("revision"):
                        raise PolicyError("This job has changed. Refresh before continuing.")
                    job.revision += 1
                result = {}
                if action == "run":
                    run = enqueue(job, request.user, scope)
                    result = {"run": run.pk, "message": f"Run #{run.pk} queued."}
                elif action == "delete":
                    if job.runs.filter(finished_at=None).exists():
                        raise PolicyError("Cancel the active run before deleting this job.")
                    result = {"message": "Job deleted.", "id": job.pk}
                    job.delete()
                else:
                    if action in ("create", "update"):
                        for field, value in form.validated_data.items():
                            setattr(job, field, value)
                        job.author = request.user
                        if not job.schedule:
                            job.enabled = True
                    else:
                        if not job.schedule:
                            raise PolicyError("This job has no schedule.")
                        job.enabled = action == "resume"
                        if job.enabled:
                            job.author = request.user
                    job.last_slot = timezone.now().replace(second=0, microsecond=0)
                    job.save()
                    result = {"message": "Job saved."}
                result.setdefault("id", job.pk)
                audit.record(
                    request,
                    f"service.job.{action}",
                    target=app,
                    detail={
                        "job": result["id"],
                        "run": result.get("run"),
                    },
                )
                return Response(result)
        except PolicyError as exc:
            return Response({"detail": str(exc)}, status=409)
        except IntegrityError:
            return Response({"detail": "A job with this name or run already exists."}, status=409)


urlpatterns = [
    path("services/<int:pk>/jobs/", Jobs.as_view()),
    path("services/<int:pk>/jobs/<int:run_id>/", Jobs.as_view(http_method_names=["get"])),
]
