"""The synthetic dataset of the end-to-end test is deterministic and matches its truth."""

import gzip
import hashlib
import sys
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"
sys.path.insert(0, str(DATA_DIR))
import make_synthetic as synth  # noqa: E402


def _digest(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_same_seed_gives_byte_identical_files(tmp_path):
    synth.generate(tmp_path / "a")
    synth.generate(tmp_path / "b")
    assert _digest(tmp_path / "a") == _digest(tmp_path / "b")


def test_truth_matches_the_committed_copy(tmp_path):
    synth.generate(tmp_path)
    assert (tmp_path / "truth.tsv").read_text() == (DATA_DIR / "synthetic_truth.tsv").read_text()


def test_layout_and_variants(tmp_path):
    variants = synth.generate(tmp_path)
    fasta = (tmp_path / "reference" / "synthetic.fa").read_text()
    assert [line[1:] for line in fasta.splitlines() if line.startswith(">")] == list(synth.CONTIGS)
    written = sorted(p.name for p in (tmp_path / "raw_data").iterdir())
    assert written == sorted(n for s in synth.SAMPLES for n in synth.fastq_names(s))
    for sample in synth.SAMPLES:
        for name in synth.fastq_names(sample):
            with gzip.open(tmp_path / "raw_data" / name, "rt") as fh:
                header, seq, plus, qual = (next(fh).strip() for _ in range(4))
            assert header.startswith(f"@{sample}.1") and plus == "+"
            assert len(seq) == len(qual) == synth.READ_LENGTH
            assert set(qual) <= synth.PROFILES[sample].characters
    # SA2's R2 is written with its own, lower, quality profile (#48).
    firsts = {}
    for mate in (1, 2):
        with gzip.open(tmp_path / "raw_data" / f"SA2_R{mate}.fastq.gz", "rt") as fh:
            firsts[mate] = [next(fh).strip() for _ in range(4)][3]
    r2 = synth.PROFILES["SA2"].mate(2)
    assert r2.tail > 0 and r2.tail_quality not in firsts[1]
    assert firsts[2].endswith(r2.tail_quality * r2.tail)
    assert synth.read_truth(tmp_path / "truth.tsv") == variants
    # Every sample differs from every other, so PCA and the tree have signal.
    profiles = {s: {v for v in variants if s in v.samples} for s in synth.SAMPLES}
    assert len({frozenset(p) for p in profiles.values()}) == len(synth.SAMPLES)
    assert {v.kind for v in variants} == {"snp", "indel"}


def test_sample_alleles_are_applied(tmp_path):
    rng = synth.random.Random(1)
    reference = synth.make_reference(rng)
    variants = synth.make_variants(rng, reference)
    for sample in synth.SAMPLES:
        genome = synth.apply_variants(reference, variants, sample)
        shift = {c: 0 for c in reference}
        for v in variants:
            if sample not in v.samples:
                continue
            start = v.pos - 1 + shift[v.contig]
            assert genome[v.contig][start : start + len(v.alt)] == v.alt
            shift[v.contig] += len(v.alt) - len(v.ref)


def auto_path(layout: str, q: float) -> str:
    """The AUTO thresholds of modules/trimming_qc.nf."""
    if layout == "paired":
        return "pe_conservative" if q >= 30 else "pe_intermediate" if q >= 25 else "pe_aggressive"
    return "se_basic" if q >= 28 else "se_aggressive"


def test_profiles_send_each_sample_down_its_trimming_path():
    """The AUTO thresholds, applied to the quality AUTO decides on (lower mate of a pair)."""
    paths = []
    for sample, profile in synth.PROFILES.items():
        q = profile.auto_quality(synth.READ_LENGTH)
        expected = auto_path(profile.layout, q)
        assert profile.trimming == expected, (sample, q)
        paths.append(profile.trimming)
        # FastQC guesses Phred+64 when no character is below Q31.
        assert min(ord(c) - 33 for c in profile.characters) < 31
    assert sorted(set(paths)) == ["pe_aggressive", "pe_conservative", "pe_intermediate",
                                  "se_aggressive", "se_basic"]


def test_one_pair_has_mates_that_only_the_lower_mate_rule_classifies_right():
    """#48: a pair whose R1 and R2 fall on different paths, so taking either mate alone,
    or their mean, would pick another path than the rule of the pipeline."""
    profile = synth.PROFILES["SA2"]
    r1, r2 = (m.mean_quality(synth.READ_LENGTH) for m in profile.mates)
    assert r1 > 36 and 25 <= r2 < 30  # the issue's example: R1 ~Q36, R2 ~Q27
    assert auto_path("paired", r1) == "pe_conservative"
    assert auto_path("paired", (r1 + r2) / 2) == "pe_conservative"
    assert auto_path("paired", min(r1, r2)) == profile.trimming == "pe_intermediate"


def test_low_quality_tails_keep_reads_through_fastp():
    """fastp drops a read with more than 40% of bases under its quality cut, so the
    bad tail must stay under that, at the cut of the path the sample takes."""
    cuts = {"pe_intermediate": 25, "pe_aggressive": 30, "se_aggressive": 30}
    for sample, profile in synth.PROFILES.items():
        if profile.trimming in cuts:
            for mate in profile.mates:
                assert mate.low_fraction(cuts[profile.trimming], synth.READ_LENGTH) < 0.4, sample


def test_one_conservative_pair_reads_into_the_adapter(tmp_path):
    """#106: SB1's short-insert pairs end in the TruSeq adapter, both mates, and only SB1
    changes: the other samples' reads come from the main generator as before."""
    synth.generate(tmp_path)
    profile = synth.PROFILES["SB1"]
    assert profile.trimming == "pe_conservative" and profile.short_inserts == 0.2
    assert [p.short_inserts for s, p in synth.PROFILES.items() if s != "SB1"] == [0] * 5
    assert synth.SHORT_INSERT[0] > 50  # above every path's minimum length
    mates = []
    for mate in (1, 2):
        lines = gzip.open(tmp_path / "raw_data" / f"SB1_R{mate}.fastq.gz", "rt").read()
        mates.append(lines.splitlines()[1::4])
    normal = round(len(mates[0]) / 1.2)
    for reads, adapter in zip(mates, (synth.ADAPTER_R1, synth.ADAPTER_R2), strict=True):
        assert all(len(r) == synth.READ_LENGTH for r in reads)
        tails = sum(adapter[:10] in r for r in reads[normal:]) / (len(reads) - normal)
        assert tails > 0.9  # read errors can hit the 10 bases looked for
        assert not any(adapter[:20] in r for r in reads[:normal])


def _too_close(variants) -> list[str]:
    """Variants within MARGIN of a contig end or MIN_SPACING of another (a deletion spans
    its REF)."""
    problems = []
    spans = [(v.contig, v.pos - 1, v.pos - 1 + len(v.ref) - 1, v) for v in variants]
    for contig, first, last, v in spans:
        if first < synth.MARGIN or last >= synth.CONTIGS[contig] - synth.MARGIN:
            problems.append(f"margin: {v}")
    for i, (contig, first, last, v) in enumerate(spans):
        for other_contig, other_first, other_last, w in spans[i + 1 :]:
            gap = max(other_first - last, first - other_last)
            if contig == other_contig and gap < synth.MIN_SPACING:
                problems.append(f"spacing: {v} / {w}")
    return problems


def test_variants_keep_their_spacing_for_any_seed():
    """Moving a deletion to an unambiguous spot used to bring it next to another variant
    for about 7% of the seeds (#51); the spot is drawn again then."""
    for seed in range(400):
        rng = synth.random.Random(seed)
        reference = synth.make_reference(rng)
        variants = synth.make_variants(rng, reference)
        assert len(variants) == len(synth.SAMPLES) + 2 * synth.SNPS_PER_CLADE + 5
        assert not _too_close(variants), (seed, _too_close(variants))


def test_another_seed_gives_its_own_consistent_dataset(tmp_path):
    seed = 2  # one of the seeds whose deletion used to land too close to a SNP
    variants = synth.generate(tmp_path / "a", seed=seed)
    again = synth.generate(tmp_path / "b", seed=seed)
    assert variants == again and _digest(tmp_path / "a") == _digest(tmp_path / "b")
    assert not _too_close(variants)
    assert (tmp_path / "a" / "truth.tsv").read_text() != (
        DATA_DIR / "synthetic_truth.tsv"
    ).read_text()


# -- sequencing errors (#115) -------------------------------------------------------------


def test_sites_map_each_read_base_to_its_genome_base():
    rng = synth.random.Random(7)
    seq = "".join(rng.choices("ACGT", k=500))
    for start, size in ((10, 300), (200, 70)):  # a normal fragment and a short insert
        forward = seq[start : start + size]
        for flipped in (False, True):
            fragment = synth.revcomp(forward) if flipped else forward
            reads = [
                ((fragment + synth.ADAPTER_R1)[: synth.READ_LENGTH], flipped),
                ((synth.revcomp(fragment) + synth.ADAPTER_R2)[: synth.READ_LENGTH], not flipped),
            ]
            for read, reverse in reads:
                sites = synth._sites("c", start, size, reverse, len(read))
                for base, site in zip(read, sites, strict=True):
                    if site is None:  # adapter
                        continue
                    _, position, on_reverse = site
                    expected = synth.revcomp(seq[position]) if on_reverse else seq[position]
                    assert base == expected


def test_a_sample_never_gets_the_same_error_twice(monkeypatch):
    """Two reads with the same error at a low-coverage site were called as a heterozygous
    variant with seed 2 (#115)."""
    monkeypatch.setattr(synth, "ERROR_RATE", 0.5)
    rng = synth.random.Random(3)
    read = "ACGTACGTAC"
    seen: set = set()
    errors: list = []
    for copy in range(200):
        reverse = copy % 2 == 1
        shown = synth.revcomp(read) if reverse else read
        sites = synth._sites("c", 0, len(read), reverse, len(read))
        mutated = synth._mutate(rng, shown, sites, seen)
        for base, original, (_, position, on_reverse) in zip(mutated, shown, sites, strict=True):
            if base != original:
                errors.append((position, synth.revcomp(base) if on_reverse else base))
    assert errors and len(errors) == len(set(errors))
    assert len(errors) <= 3 * len(read)  # at most each wrong base once per position


def test_skipped_errors_keep_the_random_sequence(monkeypatch):
    monkeypatch.setattr(synth, "ERROR_RATE", 0.5)
    read = "ACGTACGTACGTACGTACGT"
    sites = synth._sites("c", 0, len(read), False, len(read))
    plain, guarded = synth.random.Random(11), synth.random.Random(11)
    seen: set = set()
    for _ in range(20):
        synth._mutate(plain, read)
        synth._mutate(guarded, read, sites, seen)
    assert plain.random() == guarded.random()


def test_generate_tracks_the_errors_of_each_sample(tmp_path, monkeypatch):
    """Every read of generate() goes through one error set per sample, with its sites."""
    calls: list = []
    original = synth._mutate

    def spy(rng, read, sites=None, seen=None):
        calls.append((sites is not None, seen))  # kept alive, so ids stay distinct
        return original(rng, read, sites, seen)

    monkeypatch.setattr(synth, "_mutate", spy)
    synth.generate(tmp_path)
    assert calls and all(has_sites and seen is not None for has_sites, seen in calls)
    assert len({id(seen) for _, seen in calls}) == len(synth.SAMPLES)
