# Select2 theme for Bootstrap 5

Copied from [apalfrey/select2-bootstrap-5-theme](https://github.com/apalfrey/select2-bootstrap-5-theme) v1.3.3
(MIT, see `LICENSE`), which is archived. Only the `src/_*.scss` partials are kept; they are compiled through
`../select2.scss` with this project's Bootstrap variables.

Changes against the original, so that the theme follows Bootstrap 5.3 colour modes (`data-bs-theme`):

- `_variables.scss`: `$s2bs5-item-hover-bg` is `var(--bs-secondary-bg)` (was `$gray-200`), the new
  `$s2bs5-item-hover-color` is `var(--bs-body-color)`, `$s2bs5-group-color` is `var(--bs-secondary-color)` (was
  `$secondary`); new `$s2bs5-indicator-dark` and `$s2bs5-clear-filter-dark`.
- `_dropdown.scss`: the highlighted option uses `$s2bs5-item-hover-color` instead of `color-contrast()`, which can't
  be computed from a CSS variable.
- `_color-modes.scss` (new, imported last by `_include-all.scss`): in dark mode the single-select indicator uses
  `$s2bs5-indicator-dark` and the clear/remove icons get `$s2bs5-clear-filter-dark`, like Bootstrap's `.form-select`
  and `.btn-close`.
