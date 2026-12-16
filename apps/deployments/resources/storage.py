"""Paginated S3 browser. Only the requested part is held in memory."""

import re
from contextlib import closing

import boto3
from botocore.config import Config
from django.core import signing
from django.http import FileResponse

from .common import document, number, require, table
from .keys import Garage, Silo, credentials


def run(t, op, d):
    provider = Garage(t) if t.key == "garage" else Silo(t)
    with closing(
        boto3.client(
            "s3",
            endpoint_url=f"http://{t.host}:{t.port}",
            region_name=provider.region,
            aws_access_key_id=provider.root,
            aws_secret_access_key=provider.secret,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=3,
                read_timeout=15,
                retries={"max_attempts": 1},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )
    ) as s3:
        return operate(t, s3, provider, op, d)


def operate(t, s3, provider, op, d):
    if op in {"buckets", "overview"}:
        buckets = s3.list_buckets()["Buckets"]
        if op == "overview":
            # Bound overview work even if a store contains millions of objects.
            total = count = 0
            partial = len(buckets) > 5
            for item in buckets[:5]:
                if isinstance(provider, Garage):
                    stats = provider.info(item["Name"])
                    count += stats["objects"]
                    total += stats["bytes"]
                else:
                    page = s3.list_objects_v2(Bucket=item["Name"], MaxKeys=1000)
                    partial |= bool(page.get("IsTruncated"))
                    count += len(page.get("Contents", []))
                    total += sum(obj["Size"] for obj in page.get("Contents", []))
            return table(
                [
                    dict(
                        health="Connected",
                        objects=count,
                        bytes=total,
                        scope="Partial sample" if partial else "All buckets",
                        buckets=len(buckets),
                        region=provider.region,
                        endpoint=f"http://{t.host}:{t.port}",
                    )
                ]
            )
        return table(
            [
                dict(bucket=item["Name"], created=item.get("CreationDate"))
                for item in buckets
                if d.get("search", "").lower() in item["Name"].lower()
            ]
        )
    bucket = d.get("bucket")
    if op not in ("keys", "revoke", "disable"):
        require(
            bucket
            and re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket)
            and ".." not in bucket,
            "Enter a valid S3 bucket name.",
        )
    if op in {"keys", "revoke", "disable", "permissions", "create_key", "rotate", "backup"}:
        if bucket:
            s3.head_bucket(Bucket=bucket)
        return credentials(t, provider, op, d)
    if op == "create_bucket":
        if isinstance(provider, Garage):
            result = provider.admin("CreateBucket", {"globalAlias": bucket})
            provider.admin(
                "AllowBucketKey",
                dict(
                    bucketId=result["id"],
                    accessKeyId=provider.root,
                    permissions=dict(owner=True, read=True, write=True),
                ),
            )
        else:
            s3.create_bucket(Bucket=bucket)
        return {"message": "Bucket created."}
    if op == "delete_bucket":
        require(
            not t.app.bucket_connections.filter(bucket=bucket).exists(),
            "Disconnect backup storage before deleting this bucket.",
        )
        require(
            not s3.list_objects_v2(Bucket=bucket, MaxKeys=1).get("Contents"),
            "Only empty buckets can be deleted.",
        )
        s3.delete_bucket(Bucket=bucket)
        return {"message": "Bucket deleted."}
    if op == "inspect" and isinstance(provider, Garage):
        stats = provider.info(bucket)
        return table([{k: stats[k] for k in ("objects", "bytes", "unfinishedUploads")}])
    if op in ("objects", "inspect"):
        params = {"Bucket": bucket, "MaxKeys": 100 if op == "objects" else 1000}
        if op == "objects":
            params.update(Prefix=d.get("prefix", ""), Delimiter="/")
        if d.get("cursor"):
            params.update(ContinuationToken=d["cursor"])
        result = s3.list_objects_v2(**params)
        following = result.get("NextContinuationToken", "")
        items = result.get("Contents", [])
        if op == "inspect":
            return table(
                [
                    dict(
                        objects=len(items),
                        bytes=sum(x["Size"] for x in items),
                        scope="Current page" if following or d.get("cursor") else "Entire bucket",
                    )
                ],
                next=following,
            )
        folders = [dict(key=x["Prefix"], type="Folder") for x in result.get("CommonPrefixes", [])]
        return table(
            folders
            + [
                dict(key=x["Key"], type="Object", bytes=x["Size"], modified=x["LastModified"])
                for x in items
            ],
            next=following,
        )
    key = d["key"]
    require(key and len(key.encode()) <= 1024)
    item = dict(Bucket=bucket, Key=key)
    if op == "download":
        result = s3.get_object(**item)
        response = FileResponse(
            result["Body"],
            as_attachment=True,
            filename=key.split("/")[-1] or "download",
            content_type="application/octet-stream",
        )
        response["Content-Length"] = str(result["ContentLength"])
        return response
    if op == "text":
        size = s3.head_object(**item)["ContentLength"]
        if size == 0:
            return {"text": ""}
        require(
            size <= 524288,
            "Download files larger than 512 KiB to edit them.",
        )
        return {
            "text": s3.get_object(**item, Range="bytes=0-524287")["Body"].read().decode("utf-8")
        }
    if op == "save":
        require(len(d["text"].encode()) <= 524288)
        s3.put_object(**item, Body=d["text"].encode(), ContentType="text/plain; charset=utf-8")
    elif op in ("copy", "move"):
        dest = d["destination"]
        require(dest and dest != key)
        s3.copy_object(Bucket=bucket, Key=dest, CopySource=item)
        if op == "move":
            s3.delete_object(**item)
    elif op == "delete_object":
        s3.delete_object(**item)
    else:
        return multipart(t, s3, item, op, d)
    return {"message": "Object updated."}


def multipart(t, s3, item, op, d):
    salt = f"resource-upload:{t.app.pk}:{d.get('_actor', '')}"
    if op == "start":
        upload = s3.create_multipart_upload(**item)["UploadId"]
        return {"handle": signing.dumps([item, upload], salt=salt)}
    try:
        original, upload = signing.loads(d["handle"], salt=salt, max_age=86400)
    except signing.BadSignature:
        require(False, "The upload handle is invalid or expired.")
    require(original == item)
    args = dict(**item, UploadId=upload)
    if op == "cancel":
        s3.abort_multipart_upload(**args)
        return {"message": "Upload cancelled."}
    if op == "part":
        part = number(d["part"], 10000)
        require(part and d["file"].size <= 8 * 1024 * 1024)
        return {"etag": s3.upload_part(**args, PartNumber=part, Body=d["file"].read())["ETag"]}
    require(op == "finish")
    tags = document(d["parts"], list)
    require(len(tags) <= 10000 and all(isinstance(k, str) for k in tags))
    s3.complete_multipart_upload(
        **args,
        MultipartUpload={"Parts": [dict(PartNumber=i + 1, ETag=tag) for i, tag in enumerate(tags)]},
    )
    return {"message": "Upload complete."}
