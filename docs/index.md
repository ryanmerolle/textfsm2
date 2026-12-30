---
title: TextFSM2
description: "Drop-in replacement for TextFSM with a Rust core: the same API and the same output, parsed much faster."
hide:
  - navigation
  - toc
---

<!-- rumdl-disable MD013 MD033 MD041 -->
<div class="tf-home" markdown>
<nav class="tf-home-nav" aria-label="Documentation sections">
<a class="tf-home-nav__primary" href="tutorials/">Tutorials</a>
<a href="how-to/">How-to guides</a>
<a href="reference/">Reference</a>
<a href="explanation/">Explanation</a>
</nav>

<section class="tf-hero" aria-labelledby="tf-hero-title">
<div class="tf-hero__copy">
<h1 id="tf-hero-title">TextFSM, with a Rust core.</h1>
<p class="tf-hero__lede">TextFSM2 is a drop-in replacement for Google's TextFSM: the same API, the same output and the same exceptions, parsed much faster. It installs as <code>textfsm2</code>, next to <code>textfsm</code> rather than instead of it, so ntc-templates and netmiko keep installing normally.</p>
<p class="tf-command-label">Install with uv</p>
<div class="tf-install" aria-label="Install command">
<code>uv add textfsm2</code>
<button type="button" class="tf-copy" data-tf-copy="uv add textfsm2" aria-label="Copy install command">Copy</button>
<span class="tf-copy-status" aria-live="polite"></span>
</div>
<div class="tf-actions" aria-label="Get started">
<a class="tf-button tf-button--secondary" href="tutorials/quickstart/">Follow the quickstart</a>
</div>
<p class="tf-hero__aside">Passes google/textfsm's own test suite and all 7,810 tests in ntc-templates, and is differentially fuzzed against textfsm.</p>
<div class="tf-hero__alternatives" aria-label="More starting points">
<a href="how-to/migration/">Migrate from textfsm</a>
<a href="reference/templates/">Template syntax</a>
<a href="reference/benchmarks/">Benchmarks</a>
</div>
</div>
<figure class="tf-window">
<div class="tf-window__frame">
<div class="tf-window__bar" aria-hidden="true">
<span class="tf-window__controls"><i></i><i></i><i></i></span>
<strong>textfsm2 — quickstart</strong>
<span class="tf-window__tag">Python</span>
</div>
<pre class="tf-window__terminal"><span class="tf-t-prompt">&gt;&gt;&gt;</span> <span class="tf-t-cmd">import textfsm2 as textfsm</span>
<span class="tf-t-prompt">&gt;&gt;&gt;</span> <span class="tf-t-cmd">fsm = textfsm.TextFSM(open("interfaces.textfsm"))</span>
<span class="tf-t-prompt">&gt;&gt;&gt;</span> <span class="tf-t-cmd">fsm.ParseTextToDicts(open("interfaces.txt").read())</span>
[{'Vrf': 'red', 'Interface': 'eth0', 'Addr': ['10.0.0.1', '10.0.0.2']},
 {'Vrf': 'red', 'Interface': 'eth1', 'Addr': ['192.168.1.1']}]
<span class="tf-t-dim"># the same rows textfsm returns, from compiled Rust</span>
<span class="tf-t-prompt">$</span> <span class="tf-t-cmd">textfsm2 interfaces.textfsm interfaces.txt</span>
<span class="tf-t-dim">FSM Table:</span>
['Vrf', 'Interface', 'Addr']
['red', 'eth0', ['10.0.0.1', '10.0.0.2']]
['red', 'eth1', ['192.168.1.1']]</pre>
</div>
</figure>
</section>

<p class="tf-strip"><strong>Same templates, same results.</strong> Every TextFSM template and <code>CliTable</code> index runs unchanged, and anything the Rust core cannot reproduce exactly falls back to textfsm's own Python code.</p>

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

<section class="tf-bench" aria-labelledby="tf-bench-title" markdown>
<div class="tf-section__intro">
<h2 id="tf-bench-title">Faster on every workload</h2>
<p>Measured against textfsm 2.1.1 at every release: wall time, CPU time, memory and free-threaded Python. The <a href="reference/benchmarks/">benchmarks</a> have every workload and how to reproduce them.</p>
</div>

<!-- bench-chart:start -->
![ntc-templates 9.4.0 (06fa3338) parse_output (1,906 files): textfsm2 vs textfsm](assets/benchmark-ntc-light.svg#only-light)
![ntc-templates 9.4.0 (06fa3338) parse_output (1,906 files): textfsm2 vs textfsm](assets/benchmark-ntc-dark.svg#only-dark)

*Parsing all 1,906 files in ntc-templates 9.4.0 (06fa3338) with `parse_output`
(lower is better). Apple M1 Pro (macOS arm64), CPython 3.15.2, release build.*
<!-- bench-chart:end -->

<!-- bench-summary:start -->
- **Overall:** 12.3× faster than textfsm 2.1.1 (geometric mean across 7 parsing,
  threading, and end-to-end workloads; 91.9% less wall time).
- **Single-threaded parsing:** 7.3–10.2× faster (9.2× geometric mean);
  **multi-threaded (4 threads):** 33.4× faster.
- **ntc-templates `parse_output`:** 9.4× faster cold, 18.6× faster warm across
  1,906 test files of ntc-templates 9.4.0 (06fa3338).
- **Resources:** ntc-templates `parse_output` (cold cache) uses 89% less CPU
  time than textfsm 2.1.1, with a peak of 96 MB against 49 MB.
- **Free-threaded Python (3.15t):** `parse_output` across 4 threads runs 2.0×
  faster than on standard 3.15; as fast or faster on 7 of 8 workloads.
<!-- bench-summary:end -->

</section>

<section class="tf-section" aria-labelledby="tf-switch-title">
<div class="tf-section__intro">
<h2 id="tf-switch-title">Switch in one line</h2>
<p>Nothing to uninstall and no template to change. Pick the line that fits how your code reaches textfsm.</p>
</div>
<ol class="tf-flow">
<li>
<code>import textfsm2 as textfsm</code>
<div><strong>Your own code</strong><span>Every public class, method, attribute and exception keeps its textfsm name, including <code>clitable</code> and <code>texttable</code>.</span></div>
</li>
<li>
<code>textfsm2.alias_textfsm()</code>
<div><strong>Libraries that import textfsm</strong><span>Call it once at startup, before anything imports textfsm, and ntc-templates and netmiko run on TextFSM2.</span></div>
</li>
<li>
<code>uvx textfsm2 t.textfsm out.txt</code>
<div><strong>The command line</strong><span>Check a template, or compare its parse with an expected table in CI, with the same command line as textfsm.</span></div>
</li>
</ol>
</section>

<section class="tf-section" aria-labelledby="tf-goals-title">
<div class="tf-section__intro">
<h2 id="tf-goals-title">Fast without giving up exactness</h2>
<p>Every goal is measured on every pull request, and none of them may change what textfsm would return.</p>
</div>
<div class="tf-capability-list">
<p><strong>Faster ETL</strong><span>Parsing stops being the slow step in network-automation pipelines: templates compile once into a shared cache and match in Rust.</span></p>
<p><strong>Threads and free-threaded Python</strong><span>The parser releases the GIL, and on free-threaded Python (3.14t and later) it aims to be at least as fast as on standard Python.</span></p>
<p><strong>Lean on resources</strong><span>Less CPU time per parse, so each worker in a pipeline handles more devices.</span></p>
<p><strong>Exact by design</strong><span>Output, exceptions and error messages match textfsm, checked by upstream's suite, ntc-templates and differential fuzzing.</span></p>
</div>
</section>

<nav class="tf-next" aria-label="Documentation map">
<div>
<h2>Find the right doc</h2>
<p>These docs follow <a href="https://diataxis.fr">Diátaxis</a>: each section serves a distinct purpose so you can go straight to what you need.</p>
<p class="tf-footer-meta">Licensed under the <a href="https://github.com/ryanmerolle/textfsm2/blob/main/LICENSE">Apache License 2.0</a>; the Python layer and algorithms derive from google/textfsm, Copyright 2010 Google Inc. See <a href="how-to/contribute/">Contribute</a>, <a href="https://github.com/ryanmerolle/textfsm2/blob/main/AGENTS.md">AGENTS.md</a>, and the <a href="reference/security/">Security policy</a>.</p>
</div>
<div class="tf-next__links">
<a href="tutorials/"><strong>Tutorials</strong><span>Install TextFSM2, write a template and parse router output in five minutes.</span></a>
<a href="how-to/"><strong>How-to guides</strong><span>Migrate from textfsm, run ntc-templates and netmiko on it, and tune the cache.</span></a>
<a href="reference/"><strong>Reference</strong><span>Look up the API, the CLI, environment variables, template syntax and benchmarks.</span></a>
<a href="explanation/"><strong>Explanation</strong><span>Understand the goals, the Rust core and where TextFSM2 follows textfsm's main branch or 2.1.1.</span></a>
</div>
</nav>
</div>
