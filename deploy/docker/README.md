# CPU deployment

The deployment uses two immutable images and three processes:

- `astro-workbench-platform`: web UI/API on 4173 and a second container for review chat on 8030.
- `astro-workbench-agent-runtime`: Communication Service on 8010, CPU GALFIT, Claude CLI, and both MCP source variants.

Persistent state is outside the containers at `/srv/astro-workbench/data`. Replacing images does not replace accounts, projects, fit history, conversations, or result files.

Select the MCP implementation with `GALAXY_MCP_VARIANT=main` or `GALAXY_MCP_VARIANT=restrict` in the Compose environment. The default is `restrict`.

Runtime model credentials belong in `runtime.env` beside the Compose file. They are never copied into an image.

For an existing CPU deployment, `Dockerfile.*.cpu-base` reuses the validated
`astro-workbench-single-band:4.0.1` base. The two derived images share that
base layer, while their entrypoints still run as separate containers.

## NVIDIA GPU deployment for GalfitS

The optional Compose file enables Agent-driven multi-band image fitting. It
requires a CUDA 12-compatible NVIDIA driver, NVIDIA Container Toolkit, and a
local GalfitS data directory containing `templates/`. It reserves one GPU
for the fitting worker.

```sh
cd deploy/docker
BUILD_GALFITS_GPU=1 ./build-images.sh my-tag
export ASTRO_IMAGE_TAG=my-tag
export GALFITS_DATA_DIR=/absolute/path/to/galfits-data
docker compose -f docker-compose.prod.yml -f docker-compose.galfits.yml up -d
```

Use the same `runtime.env` and persistent data directories as the CPU
deployment. Select multi-band on the upload form and include one `.lyric`
per target with the FITS files it references. Optional `.prior` and
`galaxy_structure.txt` files are recorded with the source version. The text
is retained and passed to the Agent. The Agent uses the original images and
`.lyric` to propose the opening fit and reviews the residuals after each
successful run. Refine can also provide the selected result's `.gssummary`
as reference. Configure the fitting Agent and image-analysis model in
`runtime.env` or the platform's model settings.

## Optional DNS settings for internal models

On networks where the same model hostname resolves differently inside and
outside the lab, add the following variables to the existing Compose `.env`
beside these files. Replace the example values with the deployment's values.
Keep any existing image tag, storage and port settings. Leave credentials in
`runtime.env`. The local `.env` is ignored by Git and must be provisioned
separately on a new host.

```dotenv
MODEL_INTERNAL_HOST=model.example.org
MODEL_INTERNAL_IP=192.0.2.10
MODEL_INTERNAL_DNS=192.0.2.53
MODEL_FALLBACK_DNS=192.0.2.54
```

Append `-f docker-compose.model-dns.yml` after the other Compose files on
each deployment. For example, validate the GPU configuration with

```sh
docker compose -f docker-compose.prod.yml -f docker-compose.galfits.yml \
  -f docker-compose.model-dns.yml config --quiet
```

Use the same file list with `up -d` to apply it. For CPU deployments omit
`-f docker-compose.galfits.yml`. Preserve any site-specific port overrides.
Only `agent-runtime` and `chat-service` receive the hostname mapping and
ordered DNS servers. The pinned address takes precedence over DNS. Update it
and recreate both services when the model endpoint moves. Omit the DNS
override on networks that already resolve the model correctly.
