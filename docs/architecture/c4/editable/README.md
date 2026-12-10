# Editable C4 views

Each file opens in draw.io with editable labels, containers and connectors. The basename matches the Structurizr view key. Generate the starting layout with `python scripts/c4_drawio.py` after exporting the Structurizr views. Draw.io routes the editable connectors. Inspect the result and adjust the selected diagram before using it in a presentation.

The diagrams used as authored walkthrough illustrations are in [presentation](../presentation/). Keep manual variants there when you need to preserve them across regeneration.

## Native draw.io shapes and exports

The checked-in editable files carry C4 metadata and native AWS stencils. Open them directly in draw.io Desktop. Keep the AWS symbols on the deployment targets that use the corresponding services. Export to SVG after editing a view and keep the SVG next to the editable source.

For a new batch, generate bootstrap diagrams in a temporary directory and run `python scripts/c4_drawio_stencils.py INPUT OUTPUT` using a separate output directory. The stencil pass expects files without C4 metadata. Review the new output before replacing existing layouts. The Structurizr export check continues to validate its own SVGs in `docs/images`.
