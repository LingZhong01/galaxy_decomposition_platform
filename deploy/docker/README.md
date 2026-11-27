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
