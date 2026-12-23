# Current Gemini image models

Checked on 2026-12-22 against Google's documentation. `models.json` holds the
IDs, sizes, ratios, limits, prices, and sources that the scripts enforce. This
page explains them. Prices are in `cost-tracking.md`.

Contents: [Models](#models) · [Which model](#which-model) ·
[Sizes and ratios](#sizes-and-ratios) · [PNG and transparency](#png-and-transparency) ·
[Reference images](#reference-images) · [Video input](#video-input) ·
[Thinking](#thinking) · [Search](#search) · [The request](#the-request) ·
[Limits](#limits) · [Rights and provenance](#rights-and-provenance) ·
[How the facts are kept](#how-the-facts-are-kept)

## Models

| Model ID | Status | Use | Sizes | Search | Video input |
|---|---|---|---|---|---|
| `gemini-nano-banana-3` | GA since 2026-12-08, default | Most work | 1K, 2K, 4K, 8K | Web and Image | YouTube link |
| `gemini-nano-banana-2.1` | GA since 2026-10-06 | Existing workflows | 1K, 2K, 4K | Web and Image | YouTube link |
| `gemini-3.1-flash-lite-image` | GA | Fast drafts and volume | 1K | No | Refused by Banana |
| `gemini-3-pro-image` | GA | Dense text, localization, brand precision, style references | 1K, 2K, 4K | Web | No |
| `gemini-3.1-flash-image` | Deprecated since 2026-10-06 | 512 drafts only | 512, 1K, 2K, 4K | Web and Image | YouTube link |

Nano Banana 3 costs the same as Nano Banana 2.1 at each size that both have. Google
names it for new projects. Nano Banana 2.1 and the deprecated Flash model have no
announced shutdown date.

Banana does not route these, and the planner names the default instead:

- `gemini-2.5-flash-image` is deprecated and shuts down on 2027-03-15. Google
  names Lite as the replacement.
- `gemini-3.1-flash-image-preview` and `gemini-3-pro-image-preview` shut down on
  2026-06-25, the Imagen 4 endpoints on 2026-08-17.

Nano Banana 3 also cuts a subject out of a photo onto real transparency. That is an
edit with `background: "transparent"` and PNG output: see `post-processing.md`.

It can also upscale, split a picture into layers, write layered SVG, and edit with a
hard mask. This version of Banana does not offer those four.

## Which model

- Leave `model` out for normal work. That is Nano Banana 3.
- Lite is the fastest. At 1K it costs the same per picture as the default. Google
  says it is not made for many references or long edit chains.
- Pro is for precise instructions, complex layouts, dense or translated text, and
  style references. It costs about four times as much at 1K.
- Flash is only for a 512 draft.
- Start at 1K. Go higher when the picture is approved and delivery needs it.

## Sizes and ratios

Nano Banana 3, Nano Banana 2.1, and Flash take 14 ratios: `1:1`, `1:4`, `1:8`,
`2:3`, `3:2`, `3:4`, `4:1`, `4:3`, `4:5`, `5:4`, `8:1`, `9:16`, `16:9`, `21:9`.

Pro and Lite take ten: `1:1`, `2:3`, `3:2`, `3:4`, `4:3`, `4:5`, `5:4`, `9:16`,
`16:9`, `21:9`. Google's Lite page says 14 but lists these ten, so Banana allows
the ten.

An edit without a ratio takes the one of its model that is closest to the source
picture. Google does the same with the size of the input when a request names no
ratio ([image guide](https://aistudio.google.com/docs/image-generation#aspect-ratios-and-image-size),
read on 2026-12-23). Banana always names the ratio, so that the plan shows it.

`auto` means 1K. In a portfolio it means the common 1K size, so that size does not
affect the comparison. `0.5K` is accepted as another name for `512`.

A size is an area, not an edge length. Nano Banana 3 returns:

| Ratio | 1K | 2K | 4K | 8K |
|---|---|---|---|---|
| 1:1 | 1024 x 1024 | 2048 x 2048 | 4096 x 4096 | 8192 x 8192 |
| 16:9 | 1344 x 756 | 2720 x 1530 | 5440 x 3060 | 10880 x 6120 |
| 9:16 | 756 x 1344 | 1530 x 2720 | 3060 x 5440 | 6120 x 10880 |
| 21:9 | 1493 x 640 | 3061 x 1312 | 6122 x 2624 | 12244 x 5248 |

The other models differ slightly. The full tables are in Google's
[image guide](https://aistudio.google.com/docs/image-generation#aspect-ratios-and-image-size).

## PNG and transparency

JPEG is the default everywhere. Nano Banana 3 also returns PNG and takes a
`background` value:

| `background` | Result |
|---|---|
| `auto` (default) | The model decides from the prompt and the input |
| `opaque` | A filled background, even when the input has transparency |
| `transparent` | A PNG with a real alpha channel. The output type must be `image/png` |

For a transparent picture:

- Describe only the subject, or write "isolated on a transparent background".
- Do not write "checkerboard", "white background", or "solid background". The model
  may paint the squares, or leave fringes at the edge.
- For glass, smoke, and soft shadows, say what is semi-transparent.
- Check the lowest and highest alpha value of the file. A PNG in RGBA mode can still
  be fully opaque. Treat alpha below 16 as empty when you crop.

The other four models stay on JPEG. Google's API reference lists PNG for the
endpoint, but its guide shows PNG output only for Nano Banana 3, and there is no
current test of the others. PNG and WebP files are fine as reference images on
every model.

## Reference images

Google allows up to 14 per request and gives these counts per role:

| Model | Objects | Characters | Styles |
|---|---:|---:|---:|
| Nano Banana 3, Nano Banana 2.1, Flash | 10 | 4 | Not listed |
| Pro | 6 | 5 | 3 |
| Lite | Not listed | Not listed | Not listed |

Banana enforces these counts. Where Google lists none, it allows no style or
character reference, and up to 14 objects on Lite.

Every reference needs a role, a purpose, and a `disclosure_alias` that the user
recognizes. Role, purpose, and the optional `subject_id` go into the prompt as text
beside the picture. They are not fields of Google's API and do not lock identity.
The alias and the authority statement stay out of the prompt.
`prompt-engineering.md` explains how to write them.

Banana accepts PNG, JPEG, WebP, HEIC, and HEIF, 20 MB for all references together.
Both limits are ours. Google also accepts other formats and up to 100 MB per request.

HEIC, the format of iPhone photos, is on Google's
[list of input types](https://aistudio.google.com/api-reference/interactions-api/create-interaction),
read on 2026-12-23. No live test has been made here. Banana does not read its width
and height, so an edit of one needs a ratio. Do not count on Claude to open a HEIC
file: ask for a JPEG copy when the result has to be compared with the source.

## Video input

Nano Banana 3, Nano Banana 2.1, and Flash can make a picture from a video. Banana
takes an HTTPS YouTube watch or short link with a well-formed 11-character ID. It
does not check whether the video exists or is public, and a wrong link can use up
the paid attempt. Google also lists video input for Lite. Banana refuses it there,
because it has not been tested. Local video files are not supported.

State what to make from the video, such as a poster or a thumbnail. The result is a
new picture, not a frame of the video.

## Thinking

| Model | Levels | Default |
|---|---|---|
| Nano Banana 3, Nano Banana 2.1 | `minimal`, `medium`, `high` | `medium` |
| Flash, Lite | `minimal`, `high` | `minimal` |
| Pro | No choice documented for this model | Always thinks |

Thinking cannot be turned off and is billed as text output. Use `minimal` for quick
drafts, and `high` for dense text, complex layouts, or many objects. 4K and 8K at
`high` can take several minutes, so Banana waits up to ten minutes for 4K and 8K and
five for smaller sizes.

## Search

Nano Banana 3, Nano Banana 2.1, and Flash take Web Search, Image Search, or both.
Pro takes Web Search. Lite takes none. Use it only when the picture needs current
facts or a real visual reference. Image Search does not use pictures of real people.

Each search query costs extra, and Google keeps a request with Search even with
`store: false`. Prices and days are in `cost-tracking.md`.

Show the returned Search Suggestions, links, and citations together with the result,
only to the user who asked. Google's terms restrict storing or reusing them, so
Banana returns them once and does not write them to sidecars, the ledger, or presets.

## The request

All models use one endpoint:

```text
POST https://generativelanguage.googleapis.com/v1beta/interactions
x-goog-api-key: $GEMINI_API_KEY
Content-Type: application/json
```

```json
{
  "model": "gemini-nano-banana-3",
  "input": [{"type": "text", "text": "A precise visual prompt"}],
  "response_format": {
    "type": "image",
    "mime_type": "image/png",
    "aspect_ratio": "1:1",
    "image_size": "2K",
    "background": "transparent"
  },
  "store": false
}
```

Google stores requests by default. Banana therefore sends `store: false` in every
request, unless the user approved storage in order to continue the picture later. A
continuation sends `previous_interaction_id`, stays on the same storage choice, and
repeats the settings, because Google does not carry them over. On Lite, Banana does
not offer stored continuation: attach the accepted picture as a reference in a new
edit. How long Google keeps stored requests is in `cost-tracking.md`.

## Limits

- One approval covers one plan, once, with one attempt for each picture. After a
  429, a server error, a lost connection, or a timeout, make a new plan and ask again.
- A lost connection or a timeout may still have been billed. Check the project's
  spending in AI Studio before a new attempt.
- An answer can contain more or fewer pictures than planned.
- Multi-turn edits and references help consistency and do not guarantee it. Counts,
  spelling, identity, geometry, and small text can fail. Look at the picture.
- Audio input is not supported.
- Rate limits depend on the project and its tier. Read them in AI Studio instead of
  guessing. Google can also limit the spending in any 10 minutes, to $10 on Tier 1
  and $200 on Tiers 2 and 3. Whether it does depends on the account. The answer is
  then a 429 ([rate limits](https://aistudio.google.com/docs/rate-limits), read on
  2026-12-23).
- Google does not bill a request that ends in an HTTP 4xx or 5xx error
  ([billing](https://aistudio.google.com/docs/billing), read on 2026-12-23).
- There is no free tier for these models. A key is free, the calls need billing.

## Rights and provenance

Google says that all generated images carry a SynthID watermark. It names C2PA data
for Nano Banana 3 and Lite. Do not promise it for a file without checking the file. Converting, cropping, or stripping
metadata can remove provenance data.

The user needs the rights to every reference and is responsible for lawful use. Do
not present a picture as guaranteed unique, or as an endorsement by a person or
brand in it.

## How the facts are kept

Each claim in `models.json` under `claim_ledger` names its Google pages, the day they
were read, and the day by which they must be read again. `evidence_claim_ids` links
each model field to its claims. Fields under `local_policy_fields` are choices made
by Banana, not statements by Google. No copy of a page is stored, so an old claim
cannot be proven from this package alone.

To check a page as plain text, add `.md` to its address, for example
`https://aistudio.google.com/docs/pricing.md`. A claim that cannot be checked again is
removed together with what it supported.
