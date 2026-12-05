# Object storage: local disk or any S3-compatible bucket

Artifact files live in an object backend. The default is local disk, which
needs no configuration. Pick S3 when files must survive container
replacement, be shared across replicas, or live in a cloud bucket.

## Backends

| Backend | When to use |
| --- | --- |
| `local` (default) | Single instance, files under `ARTIFACT_STORAGE_PATH` (`./data/artifacts`). Zero config. |
| `s3` | Any S3-compatible bucket: AWS S3, MinIO, Cloudflare R2, Backblaze B2, Wasabi, DigitalOcean Spaces, GCS S3-interop. One endpoint knob covers all of them. |

GCS and Azure Blob are not implemented: the S3 API covers every
S3-compatible service, and the other two need their own SDKs. Say so
plainly instead of pretending otherwise.

## Configuration

Precedence, like every other deployment setting: env var > `agentos.config.yaml`
> Admin UI saved value > default.

| Setting | Env var | Default |
| --- | --- | --- |
| Provider | `STORAGE_PROVIDER` (`local` \| `s3`) | `local` |
| Endpoint URL | `S3_ENDPOINT_URL` | empty (real AWS S3) |
| Bucket | `S3_BUCKET_NAME` | empty |
| Region | `S3_REGION_NAME` | `us-east-1` |
| Access key ID | `S3_ACCESS_KEY_ID` | empty |
| Secret access key | `S3_SECRET_ACCESS_KEY` | empty |
| Addressing style | `S3_ADDRESSING_STYLE` (`auto` \| `path` \| `virtual`) | `auto` |
| Key prefix | `S3_KEY_PREFIX` | `agentos/` |

In `agentos.config.yaml` the same keys are `storage_provider`,
`s3_endpoint_url`, `s3_bucket_name`, `s3_region_name`, `s3_access_key_id`,
`s3_addressing_style`, `s3_key_prefix` (plus `s3_secret_access_key`,
though env is the preferred place for the secret).

The Admin UI (Admin Settings, Object storage section) edits the non-secret
fields and accepts a secret key, which is stored Fernet-encrypted with the
same scheme provider keys use. The secret is never returned by any API.
Fields locked by env or config file show as read-only, like every other
deployment setting.

## Per-service notes

- **AWS S3**: leave `S3_ENDPOINT_URL` empty, set bucket + region + keys.
  Omit both keys to use the default AWS credential chain (IAM role).
- **MinIO**: set `S3_ENDPOINT_URL` to `http://minio:9000` (or your host),
  `S3_ADDRESSING_STYLE=path`.
- **Cloudflare R2**: endpoint `https://<account-id>.r2.cloudflarestorage.com`,
  region `auto` (R2 ignores it; `us-east-1` also works).
- **Backblaze B2**: endpoint `https://s3.<region>.backblazeb2.com`.
- **Wasabi / DigitalOcean Spaces**: endpoint is the service's S3 endpoint,
  region is the region the bucket lives in.

The bucket must already exist. AgentOS never auto-creates it (Dify and
Open WebUI do the same); the Admin UI test-connection call reports a
missing bucket instead of creating one.

## Downloads

S3-backed artifacts download through a short-lived presigned URL (300s,
Dify's `FILES_ACCESS_TIMEOUT`), so the browser never sees credentials and
the server never proxies bytes it does not have to. Local files stream
through the API. There is no HMAC-signed local download URL yet; the API
stream is the local path.

## Switching backends never migrates files

Changing the provider only affects files written after the change. An
artifact records the backend its bytes live on, so old files keep working
from where they are. To copy local files into a bucket, run the migration
helper (dry-run first):

```bash
python scripts/migrate_storage.py --dry-run
python scripts/migrate_storage.py
```

It copies every local key into the configured bucket under the configured
prefix, verifies by size and MD5, skips keys already present with the same
checksum (idempotent), and prints a per-file report as JSON with
`--json`. It never deletes local files: delete them yourself once you
have verified the bucket.

## What the storage backend does not cover

`STORAGE_PROVIDER` covers artifact files only. It does not change the
database backend (`STORAGE_BACKEND`: sqlite/firestore) or the vector
store. That split is the same as Open WebUI's.
