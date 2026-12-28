# Design: Bundling (external-reference translation)

> **Status:** Draft / RFC · **Owner:** @RonnyPfannschmidt
> **Related issues:** #76, #122, #151, #173 (and context for #126)

## 1. Context & motivation

Prance can process a multi-file spec in two fundamentally different ways:

- **Inline / dereference** — replace each `$ref` node with a *copy* of the
  referenced subtree. This is `ResolvingParser`'s default
  (`resolve_method=TRANSLATE_DEFAULT`). It produces a single self-contained
  document, but it duplicates shared subtrees, cannot represent recursive
  types without a recursion handler, and — most importantly for consumers —
  **loses the identity of named components**.

- **Bundle / translate** — keep references as references, but relocate every
  external target into the root document's `components` and rewrite the `$ref`
  to point at its new local location. Nothing is inlined; shared and recursive
  types stay shared.

Bundling is increasingly the preferred shape for downstream tooling,
especially **code generators**: keeping types in `components` and sharing them
by `$ref` avoids the divergent-but-almost-identical anonymous types that
inlining produces, which are a well-known source of codegen traps. Several
open issues are really requests to make bundling first-class and correct
(#76, #122, #173) or to preserve component identity through it (#151).

The problem: prance currently has **two independent, diverging bundling
implementations**. This document proposes unifying them into one engine with
well-defined behaviour for component typing, naming, and non-`$ref` reference
sites.

## 2. Terminology

| Term | Meaning |
|------|---------|
| **Reference site** | A location in the document that points elsewhere — a `$ref` node, or a reference-bearing string like a `discriminator.mapping` value. |
| **Target** | The `(document URL, JSON-pointer)` a reference site resolves to. |
| **Inline** | Replace a site with a copy of the target's value. |
| **Bundle / translate** | Move the target into the root `components` and rewrite the site to a local `$ref`. |
| **Component bucket** | The `components/<type>` map a bundled target lands in (`schemas`, `parameters`, `responses`, …; Swagger 2.0: top-level `definitions`, `parameters`, `responses`). |

## 3. Current state

### 3.1 Two implementations

**A. `RefResolver` — `TRANSLATE_EXTERNAL`** (`prance/util/resolver.py`)
The actively-maintained engine. Two-phase, fully iterative, with structural
sharing (O(N)), cycle detection, and `recursion_limit` handlers. Bundling is a
mode of the same engine:

- `_translate_value` (`resolver.py:518`) bundles a target **only** when
  `resolve_method == TRANSLATE_EXTERNAL` **and** `parsed_url.path != ref_url.path`
  (i.e. the target is in another file). It returns `{"$ref": "#/components/schemas/" + name}`.
- `_collect_soft_refs` (`resolver.py:592`) computes the name as
  `<file-stem>_<obj-path…>` and stashes the value in `__soft_dereference_objs`,
  which is merged into `components/schemas` at the end (`resolver.py:253-258`).

**B. `_RefTranslator`** (`prance/util/translator.py`, behind the private
`_TranslatingParser`) — an older, standalone walker contributed in #101.
Deep-copies, then for each `$ref`:

- **root-document refs** (`translator.py:149`, `ref_url.path == self.url.path`)
  are rewritten to a **local `#/<obj-path>`** — the behaviour #76 asks for.
- external refs use `_reference_key` (`translator.py:11`, identical naming
  scheme to `_collect_soft_refs`) and land in `components/schemas`
  (`translator.py:159`).

### 3.2 Divergence

| Aspect | `_RefTranslator` (B) | `RefResolver` TRANSLATE_EXTERNAL (A) |
|--------|----------------------|--------------------------------------|
| Ref back into **root doc** | rewritten to local `#/…` ✅ (**#76**) | **inlined** — no local rewrite ❌ |
| Bucket for bundled target | always `components/schemas` (**#122**) | always `components/schemas` (**#122**) |
| Naming scheme | `<file>_<path>` | `<file>_<path>` (same) |
| `discriminator.mapping` strings | ignored (**#173**) | ignored (**#173**) |
| `resolve_types` filtering (internal/http/files) | none | full |
| Recursion | placeholder guard, supports cycles | two-phase unroll + handlers |
| Structural sharing | deep copies | shared, O(N) |
| Public API | `_TranslatingParser` (private, unstable) | `ResolvingParser(resolve_method=…)` |

**Consequence:** users following the documented `ResolvingParser` path get
A (no root-ref rewrite); users who find `_TranslatingParser` get B (different
naming lifecycle, no `resolve_types`). Both mis-bucket non-schema refs.

## 4. Problems to solve

1. **One engine.** Converge on A (`RefResolver`) — it has the maintained
   traversal, sharing, recursion, and `resolve_types` filtering — and fold B's
   root-ref behaviour into it. Retire B.
2. **Component-type routing** (#122). Bundled targets must land in the bucket
   matching their kind, not always `schemas`.
3. **Naming & collision policy** (#151, #173). Names must be stable, prefer the
   original component name, resolve collisions deterministically, and
   optionally record the source name for codegen.
4. **Non-`$ref` reference sites** (#173). Discover and rewrite reference-bearing
   *strings*, starting with `discriminator.mapping`.
5. **Root-document references** (#76). Rewrite to local `#/…` consistently.
6. **Public API.** A stable, documented bundling entry point; deprecate the
   underscore-private `_TranslatingParser`.

## 5. Proposed design

### 5.1 Single engine

Make `RefResolver` the sole bundling implementation. `_RefTranslator` /
`_TranslatingParser` become thin deprecated shims that delegate to
`RefResolver(resolve_method=TRANSLATE_EXTERNAL, …)`, then are removed after a
deprecation window.

### 5.2 Component-type routing (#122)

Choose the target bucket from the **reference context**, in priority order:

1. **Pointer-derived** — if the target JSON-pointer is
   `#/components/<type>/<Name>` (OAS 3.x) or `#/<definitions|parameters|responses>/<Name>`
   (Swagger 2.0), reuse `<type>`.
2. **Site-derived** — otherwise infer from where the *referencing* site sits
   (e.g. a ref under `…/parameters/[n]` is a Parameter Object; under
   `responses/<code>` a Response Object). A small map from spec location →
   component type drives this.
3. **Fallback** — bare external files with no type context (e.g.
   `$ref: ./pet.yaml` pointing at a whole file) default to `schemas`, which
   matches today's behaviour and is correct for the overwhelmingly common case.

Emit into `components/<type>` (3.x) or the corresponding top-level map (2.0).
Replace the hardcoded `"#/components/schemas/"` in `_translate_value`
(`resolver.py:527`) and the merge block (`resolver.py:253-258`) with
bucket-aware equivalents.

### 5.3 Naming & collision policy (#151, #173)

Introduce a `NamingStrategy` (a small callable/strategy object) that maps a
target `(url, pointer)` to a component name:

- **Default:** prefer the **original component name** — the last pointer
  segment when the target is `…/<type>/<Name>`. This directly satisfies #151's
  spirit (names survive bundling) and produces clean, codegen-friendly refs.
- **Collision resolution:** when two distinct targets want the same name,
  qualify deterministically (e.g. append a file-stem or a short hash suffix),
  and record the mapping so it's stable across runs.
- **Legacy:** keep the current `<file>_<path>` scheme available as an opt-in
  strategy for backward compatibility.
- **Keep-name annotation (opt-in, ties to #151):** optionally stamp the source
  name onto the bundled component (`x-schema-name` or `title`) so generators
  that consume the *inlined* output can still recover it. Gated by a flag;
  decision on field name is an open question (§8).

### 5.4 Non-`$ref` reference sites (#173)

`reference_iterator` (`prance/util/iterators.py`) only yields `{"$ref": …}`
objects. Add a **soft-reference registry**: a declarative list of OAS locations
whose *string values* are references, each with how to interpret them. Initial
entries:

- **`discriminator.mapping` values** — schema name *or* URI reference
  (OAS Discriminator Object). Only **URI-form** values are bundled (heuristic:
  contains `/`, `#`, or a file extension / scheme; bare tokens are schema names
  and left untouched). Resolve with the same base-URL process as `$ref`, ensure
  the target is bundled into `components/schemas`, and rewrite the value to the
  **local string** `#/components/schemas/<name>`. **Never** inline a schema
  object into `mapping` — that is invalid OAS (the core point of #173, and why
  #155 was closed).
- **`Link Object.operationRef`** — URI reference to an operation; same
  string-rewrite treatment (secondary; can land in a follow-up).

Design the registry so new soft-ref locations are one table entry, not new
traversal code. Out of scope for now: `externalValue` on examples and
`externalDocs.url` — these point at *content/URLs*, not bundleable components.

### 5.5 Root-document references (#76)

Adopt B's rule into the engine: when a site's target resolves to the **root
document** (`ref_url.path == parsed_url.path`), rewrite it to a local
`#/<pointer>` instead of inlining. In `_translate_value`, the current guard
`parsed_url.path != ref_url.path` is exactly the branch to change — same-path
targets should become local `$ref`s under `TRANSLATE_EXTERNAL`, not fall
through to inlining.

### 5.6 Recursion & structural sharing

Unchanged — keep `RefResolver`'s two-phase engine, `recursion_limit`, and the
handler protocol (`default_reclimit_handler`, `keep_ref_on_recursion`,
`permissive_object_on_recursion`). Bundling composes with these as today.

## 6. Public API

- **Document** `ResolvingParser(..., resolve_method=TRANSLATE_EXTERNAL)` as the
  supported bundling mode, or add a dedicated surface —
  `BundlingParser` / `prance.bundle(url, **opts)` — that wraps it with
  bundling-appropriate defaults (`resolve_method=TRANSLATE_EXTERNAL`, keep-name
  on). Preferred: a named `BundlingParser`, so "bundle" is discoverable and the
  default `resolve_method` of `ResolvingParser` need not change.
- **Deprecate** `_TranslatingParser` / `_RefTranslator` with a `DeprecationWarning`
  that points at the new surface; delegate internally; remove after one release.

## 7. Issue → section map

| Issue | Addressed by |
|-------|--------------|
| #76 Extend partial resolution | §5.1, §5.5 (root-ref rewrite in the unified engine) |
| #122 Non-schema refs mis-bucketed | §5.2 component-type routing |
| #151 Keep schema name | §5.3 name-preserving default + opt-in keep-name annotation |
| #173 discriminator.mapping rewrite | §5.4 soft-reference registry (string→string) |
| #126 Components-only file | Adjacent: bundling implies resolve-without-full-validation; coordinate the `validate=False` path there |

## 8. Open questions

1. **Default `resolve_method`.** Leave `ResolvingParser` inlining by default and
   introduce `BundlingParser`, or flip defaults? (Leaning: keep default, add
   `BundlingParser`.)
2. **Keep-name field.** `x-schema-name` vs `title` vs both; on by default in
   bundling mode or opt-in? (Coordinate with #151.)
3. **Naming default.** Original-name-with-collision-suffix vs the legacy
   `<file>_<path>`. Backward-compat implications for existing `TRANSLATE_EXTERNAL`
   users who may depend on current names.
4. **mapping URI heuristic.** Exact rule to classify a `discriminator.mapping`
   value as URI-form vs schema-name.
5. **Swagger 2.0 buckets.** Confirm the 2.0 mapping (`definitions`, top-level
   `parameters`, `responses`) and behaviour when a 2.0 target has no natural bucket.

## 9. Testing strategy

New fixtures under `tests/specs/` and cases covering:

- Non-schema external refs → correct `components/<type>` bucket (#122), incl. a
  `$ref` to an external parameter and an external response.
- `discriminator.mapping` with external + relative URIs → rewritten to local
  string refs; adjacent `oneOf` `$ref`s still resolve; **regression guard** that
  mapping values remain strings and are never schema objects (#173).
- Ref back into the root document → local `#/…` under bundling (#76).
- Name collisions across two files → deterministic, stable names (#151/§5.3).
- Recursive external type under bundling → shared, no inlining, no overflow.
- Parity: the deprecated `_TranslatingParser` and the unified engine produce
  equivalent output on the existing `tests/specs/translating_parser/*` fixtures.
