# Map layer list (v1)

[`browser/maps/layers.json`](../../browser/maps/layers.json) names the catalog layers that a map can offer to people. GitHub Pages publishes it at https://town-of-provincetown.github.io/data-catalog/maps/layers.json. The format is [`layer-list.schema.json`](../../maps/schema/v1/layer-list.schema.json).

A [map manifest](manifests.md) says where the files are. This list says what each layer is called, which color it has and which facts to show about a feature. Every tool that reads it draws the same colors and legend.

- **It is always the latest.** `manifest_url` points to the live `current.json`. A layer names an asset ID, never an edition. A new edition reaches every reader without a change here.
- **It is separate from the manifest.** A color or a label can change without a new edition of the data.
- **Any organization can publish one.** Put a layer list and a map manifest on a public HTTPS address.

## Fields of a layer

| Field | Meaning |
| --- | --- |
| `id` | A stable name. A reader saves it, so never reuse it for another layer. |
| `title`, `description` | The words that people see. |
| `asset` | The `id` of an asset in the manifest. |
| `source_layer` | The layer inside a vector tile file. Leave it out for a picture. |
| `draw` | `geometry` (`polygon`, `line`, `point`), `color`, `outline`, `opacity`, `width`, `dashed` and `label_field`. `color_by` gives one color and one legend line for each value of a field. |
| `facts` | The fields to show when a person selects a feature, in order, with their labels. |

A reader ignores a layer whose asset is not in the manifest. Numeric grids (flood and weather) are not in the list, because a reader needs more code to draw them.

Colors match [`styles.mjs`](../../maps/client/styles.mjs). `python -m unittest tests.maps.test_layer_list` checks the list.
