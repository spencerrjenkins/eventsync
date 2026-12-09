# 6. PySide6 for the desktop app

**Status:** accepted

## Context

The program needs a Mac interface that looks native and can be tested as rigorously as the engine.
The engine, its validation models and its tests are all Python.

## Decision

Build the app with PySide6 widgets, in a `gui/` package that holds no business logic, installed through
an optional `gui` extra. All behavior sits in a toolkit-free `control/` package.

## Consequences

- One language, and the app uses the same config models and engine directly with no bridge.
- pytest-qt drives real widgets, so the interface is tested with the same tools as everything else.
- The look comes from Qt's `macos` style, which is close to native but will not track each new macOS
  design as closely as SwiftUI. Qt 6.12 documents support through macOS 26; macOS 27 was tested by hand.
- Installing the extra costs about 350 MB. The command-line program does not need it.
- A later SwiftUI front end would replace `gui/` only, though `control/` would then need a bridge.

Alternatives are compared in [GUI-DESIGN.md](../GUI-DESIGN.md), section 5.
