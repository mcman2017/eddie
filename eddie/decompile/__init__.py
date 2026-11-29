"""The Lean-to-human decompiler: proof chapters written from the Lean source itself.

`bundle` picks each chapter's declarations and reads their exact Lean text (with the pinned
Mathlib definitions they cite), `prompts` turns that into a draft request and refine requests,
`parse` and `checks` read a reply back and decide whether it may be shown, `store` keeps every
version in a preview database that is never shipped, and `run` drives it all through the
pipeline's call slots. `provider` holds the locks that keep Ember out unless asked for by name.
"""
