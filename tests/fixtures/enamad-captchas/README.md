# Enamad CAPTCHA fixtures

These images were fetched from Enamad's public `refreshCapt` endpoint on
2026-12-03. They contain generated challenge text, without session cookies or
challenge tokens. `labels.json` separates training images from validation images;
the template builder never reads the validation group.

The `sample-*` labels were visually transcribed. The `live-challenge-*` images
were collected during a subsequent live scrape. Enamad accepted the recorded
labels for live challenges 01 and 03-09. Challenge 02 was initially submitted as
`4N0CZ` and rejected; its label was corrected to `4NOCZ` after comparing its empty
center with the center dot in server-accepted `PE0I8` (challenge 09).

Challenge 09 is a training image supplying the digit `0`; the other live images
are validation images. In total there are 18 training images and 19 validation
images. The templates store 90 glyphs covering all 36 uppercase ASCII letters
and digits. No installed font files or external inference services are needed
for the template fast path.
