# Project status and what is next

!!! warning "Experimental and heavily AI-assisted"

    This is my first Python package with a Rust core, and most of that Rust
    was written with AI coding assistants ("vibe-coded") while I was still
    learning the language. I have applied the software engineering habits I
    trust: upstream's test suite, every ntc-templates test, differential
    fuzzing against textfsm, strict linting, and CI on every change. I have
    polished it as far as I can, but no experienced Rust developer has
    reviewed the core yet. Try it in your own pipelines before you depend on
    it, keep `textfsm` as a fallback, and
    [report](https://github.com/ryanmerolle/textfsm2/issues/new/choose)
    anything that behaves differently from textfsm.

[Compatibility](compatibility.md) lists what TextFSM2 is checked against, and
the [goals](../index.md#goals) say what it is for.

## Exploring next

--8<-- "README.md:next"

Ideas and pull requests are welcome; see
[Contribute to TextFSM2](../how-to/contribute.md).
