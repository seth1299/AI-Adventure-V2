# Bundled default images

Use descriptive filenames and these directories to classify artwork:

- `locations/game_genres/fantasy/art_styles/digital_art/cottage.png`
- `items/game_genres/fantasy/art_styles/digital_art/leather_backpack.png`
- `skills/game_genres/cyberpunk/art_styles/watercolor/lockpicking.png`
- `skills/art_styles/digital_art/first_aid.png`

The app matches the adventure's genre and art style to the folder names and the
subject to the filename. Use `sci-fi` for new Sci-Fi genre folders. The app also
recognizes `science_fiction` and checks each genre in a multi-genre setup. Use an
image style identifier such as `digital_art`, `watercolor`, or `film_noir`.
Locations require both descriptors. Items and skills can use `art_styles` alone
to match any genre in that style. Unclassified item and skill art is available
as a generic fallback. PNG, JPEG,
WebP, and BMP files are discovered automatically.

The build scripts include this directory. Rebuild after adding artwork for a release.
Source runs discover files directly. Gemini receives eligible relative paths and
may select `default_image` for a new item or skill. The app can match themed art
locally, including by the type named in a location's description. Existing uploads
and generated art take precedence in their save. New games preview eligible
bundled and cross-save images before offering generation. Bundled art also works
when generation is disabled.

Cross-save reuse checks the saved genre, art style, subject, and resolution of
the cached image. Cached artwork that predates genre tracking is still usable in
its original save. Bundled files are read in place, preserving the originals.
