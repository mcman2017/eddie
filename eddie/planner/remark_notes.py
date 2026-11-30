"""The 20 milestones of the author's 4-page remark (alpo.ge/remark.pdf), in our own words, and where the Lean
states each one ($0, hand-curated, checked by `remark_crosswalk.build_crosswalk`).

The remark's numbered list is a rough discovery timeline. Its author calls it a rough timeline that may need
editing on reflection, and says the Lean should suffice to clarify everything. So nothing here is
taken on trust. Each anchor is a declaration of the archive that the builder checks is live (the final theorems
use it) and sits in the chapter named. Its status says how closely the Lean matches the milestone:

* `exact`: a Lean statement says the milestone's formula or named theorem (the gloss was written after
  reading the declaration's body);
* `named`: declarations are named for the milestone's object;
* `related`: the same machinery, not the milestone's specific device.

A milestone with no anchor is `not named` (no declaration of the archive names it) or `outside the cone` (the
archive has it, but the final theorems never use it). Every gist is a paraphrase written for this file; the
remark's other pages (acknowledgements, footnotes, anything about people or software) are left out on purpose,
and `tests/test_remark_crosswalk.py` keeps it that way.
"""

from __future__ import annotations

from dataclasses import dataclass

SOURCE = {
    "author": "Levent Alpöge",
    "title": "remark",
    "url": "https://alpo.ge/remark.pdf",
    "sha256": "3fc97784b71ddd44ff8aa0a177e99622a1c61b13cfa843a0989ee4a7a0cfeb8d",
    "date": "2026-11-20",
    "pages": 4,
}

# The remark's central idea (its pages 1 and 3), paraphrased. Models may use it only as attributed motivation.
IDEA = (
    "Over function fields, Stepanov proved the Riemann hypothesis with an auxiliary function that vanishes to "
    "high multiplicity at the points being counted; multiplicity needs derivatives, and whole numbers have no "
    "derivative. The remark describes this proof as a descendant of Stepanov's argument in which multiplicity "
    "is produced in a natively automorphic way, by chaining theta lifts: for a von Mangoldt sum of length X, "
    "the chain has length about the square root of X, each lift mimicking one order of multiplicity. The "
    "decisive sign, it says, was seeing multiplicity 2 on O(2, n) through a natively automorphic determinant, "
    "and then winning more multiplicity with more theta lifts."
)

# The idea's single line about the chain length, as the summary page shows it (paraphrase, page 1).
CHAIN_LINE = ("For a von Mangoldt sum of length X, the chain of theta lifts has length about √X, each lift "
              "mimicking one order of multiplicity.")

STATUSES = ("exact", "named", "related", "not named", "outside the cone")
STATUS_WORDS = {
    "exact": "a Lean statement says it",
    "named": "the archive names it",
    "related": "related machinery in the Lean",
    "not named": "no declaration of the archive names it",
    "outside the cone": "in the archive, but unused by the final theorems",
}


@dataclass(frozen=True)
class Milestone:
    n: int
    date: str
    title: str
    gist: str  # one or two sentences, our words
    tex: str = ""  # the remark's formula, in KaTeX, when it gives one
    absent: str = ""  # for a milestone with no anchor: why (no declaration names it, or outside the cone)


@dataclass(frozen=True)
class RemarkAnchor:
    n: int  # the milestone
    chapter: int  # the chapter (flow order + 1) the declaration must sit in
    name: str
    status: str  # exact | named | related
    gloss: str  # what the declaration says, in a few plain words


MILESTONES: tuple[Milestone, ...] = (
    Milestone(1, "2026-10-06", "The Stepanov determinant",
              "Stepanov's function-field method rests on an auxiliary polynomial that vanishes to high multiplicity; "
              "the first step was a determinant playing that role.",
              absent="No declaration of the archive names Stepanov or a Stepanov determinant."),
    Milestone(2, "2026-10-09", "Derivations on a CM curve",
              "On a CM curve, for a prime p inert in K, the p-th iterate of the invariant derivation D vanishes, "
              "and the values Dᵃθ(0)/Ωᵃ are divisible by an explicit power of p.",
              r"D^{p}\equiv 0,\qquad p^{\,a/p+a/p^{3}+\cdots-O(\log a)}\ \Big|\ \frac{D^{a}\theta(0)}{\Omega^{a}}"),
    Milestone(3, "2026-10-19", "Counting points on a path quadric",
              "A sign-only route to the Weil bound: write qN = Mᵏ + R for the quadric x₁x₂ + ⋯ + xₖ₋₁xₖ, where R "
              "has square-root cancellation and Mᵏ has the opposite sign; on a CM curve the quadric comes with a "
              "Poincaré bundle whose sections are thetas.",
              r"qN = M^{k} + R,\qquad x_1x_2 + x_2x_3 + \cdots + x_{k-1}x_k"),
    Milestone(4, "2026-10-06", "Positivity from a determinant",
              "The Weil functional is nonnegative on indicator functions, W(1_S) ≥ 0, by a determinant: Stepanov's "
              "method with multiplicity one, then bootstrapped.",
              r"W(\mathbf{1}_S)\ \ge\ 0",
              absent="No declaration of the archive names the Weil functional, its positivity, or a bootstrap."),
    Milestone(5, "2026-10-20", "The smoothed von Mangoldt sum",
              "Work with Λ through the smoothed sum below; the Guinand–Weil explicit formula supplies the sign, and "
              "a variance test function makes the problem look like a trace formula.",
              r"\sum_{n\le X}\Lambda(n)\Big(\frac{X}{n}-1\Big)\;-\;X\log X\;+\;(1+\gamma)\,X"),
    Milestone(6, "2026-10-08", "Positivity gives a zero-free region",
              "Positivity of W on the indicator of (0, 1] plus a weight of size about X^η on (0, 1/X] gives the "
              "threshold 1 − η.",
              r"W\big(\mathbf{1}_{(0,1]}+(\sim X^{\eta})\,\mathbf{1}_{(0,1/X]}\big)\ \ge\ 0\ \Longrightarrow\ >1-\eta"),
    Milestone(7, "2026-10-14", "Determinants with GGP periods",
              "Determinants for W whose entries are Gan–Gross–Prasad periods, with values 0 and 1 for interlacing "
              "weights, or up to m for non-interlacing ones."),
    Milestone(8, "2026-11-15", "Iterated theta lifts",
              "Chain theta lifts between totally definite unitary groups, π ↦ π ⊞ μⱼ[t]; each lift wins one order of "
              "multiplicity, and the chain is taken about √X long.",
              r"U(X_0)\to U(X_1)\to\cdots\to U(X_m),\qquad m\asymp\sqrt{X}"),
    Milestone(9, "2026-11-15", "Norms, levels and divisibility",
              "Norms and levels of the lifts, with the order-m terms cancelling, and divisibility proved through "
              "the Chowla–Selberg formula, the Weyl dimension formula and the Siegel mass formula."),
    Milestone(10, "2026-11-15", "A divisibility lower bound",
              "A sufficient lower bound on the divisibility of the m-fold iterated lift."),
    Milestone(11, "2026-10-06", "An Iwasawa tower",
              "An Iwasawa tower, by analogy with pigeonholing over the extensions F_{qⁿ}/F_q."),
    Milestone(12, "2026-11-15", "The seesaw",
              "By a seesaw identity (Rallis), the period of the iterated lift is a Bessel period, independent of "
              "the Hecke characters."),
    Milestone(13, "2026-10-06", "Bost's slope inequality",
              "Bost's slope inequality from Arakelov geometry: a map of controlled norm bounds the slope of a "
              "lattice by the largest slope of its target."),
    Milestone(14, "2026-11-15", "The cost of each lift",
              "A precise count of what each lift costs shows that a priori the method stops at 2/3; getting past "
              "it needs a main term, twisting, and a kind of division."),
    Milestone(15, "2026-11-15", "Gluing an integral structure",
              "Glue an integral structure across Hecke characters, for extra averaging (a greatest common divisor)."),
    Milestone(16, "2026-10-14", "A relative trace formula",
              "A relative trace formula, met in a different half-plane argument: automorphy of μ on a sixfold "
              "cover of GL₅, Cauchy–Schwarz down to the norm of a projected Poincaré series, and approximate "
              "orthogonality of the columns of the integral structure."),
    Milestone(17, "2026-11-15", "Galois cohomology and a weakening of Vandiver",
              "For the classes in the Galois cohomology group below that twisting cannot kill, prove a significant "
              "weakening of Vandiver's conjecture.",
              r"H^{1}\big(\mathfrak{o}_E[1/\ell],\ \mathbb{Q}_\ell/\mathbb{Z}_\ell(-e)\big)"),
    Milestone(18, "2026-11-15", "Covolumes, indices and congruences",
              "Compute covolumes, the index of theta series, and congruences between lifts and automorphic forms."),
    Milestone(19, "2026-10-19", "Choosing the tower",
              "A precise choice of the Iwasawa tower, using Behrend.",
              absent="The archive's BehrendSets development lies outside the proof cone: the final theorems never "
                     "use it."),
    Milestone(20, "2026-11-16", "GRH",
              "The generalized Riemann hypothesis."),
)

# Each anchor: (milestone, chapter, declaration, status, gloss). Chapters are the book's (flow order + 1).
ANCHORS: tuple[RemarkAnchor, ...] = (
    # 2: the invariant derivation and its p-th iterate on formal groups; CM curves
    RemarkAnchor(2, 16, "GlobalTheory.T.constantCoeff_pIterate_invariantDerivation_coord", "named",
                 "the constant coefficient of the p-th iterate of the invariant derivation, in coordinates"),
    RemarkAnchor(2, 16, "GlobalTheory.T.convPow_ofConv_sub_constantCoeff_invariantDerivation", "named",
                 "powers of the invariant derivation on a p-divisible group, modulo an ideal containing p"),
    RemarkAnchor(2, 16, "GlobalTheory.Published.cmCurveGoodOutsidePrime", "related",
                 "a CM curve with good reduction outside a prime"),
    RemarkAnchor(2, 16, "GlobalTheory.T.inertPrimeLossBound_eventually", "related",
                 "an eventual bound on the loss at inert primes, for a family"),
    RemarkAnchor(2, 10, "GlobalTheory.CMCurves.exists_integral_curve", "related", "an integral model of a CM curve"),
    # 3: point counts on quadrics
    RemarkAnchor(3, 16, "GlobalTheory.CompanionTheory.SW.QuadricCount.count_mul_card", "related",
                 "a point count on a quadric over a finite field"),
    RemarkAnchor(3, 18, "GlobalTheory.CompanionTheory.SW.QuadricUnit.card_quadric_unit", "related",
                 "the number of unit points on a quadric"),
    # 5: the smoothed von Mangoldt sum, the explicit formula, Turán's power sums
    RemarkAnchor(5, 3, "Formalism.Gz", "exact",
                 "Gz(x) = Σ_{n≤x} Λ(n)(x/n − 1) − x log x + (1 + γ)x, the remark's smoothed sum"),
    RemarkAnchor(5, 3, "Formalism.Sz", "exact", "Sz(x) = Σ_{1≤n≤⌊x⌋} Λ(n)(x/n − 1), the von Mangoldt part of Gz"),
    RemarkAnchor(5, 3, "Formalism.HermitianLattices.Ext.PrimesInProgressions.T2.turan2Main", "named",
                 "Turán's power-sum theorem: some power sum of unit-bounded complex numbers is not too small"),
    RemarkAnchor(5, 3, "Formalism.HermitianLattices.Ext.PrimesInProgressions.smoothed_explicit_formula", "named",
                 "a smoothed explicit formula for primes in progressions"),
    RemarkAnchor(5, 10, "GlobalTheory.ExplicitFormula.truncated_explicit_formula", "named",
                 "the truncated explicit formula for a primitive Dirichlet character, with its zeros up to height T"),
    RemarkAnchor(5, 10, "GlobalTheory.T.explicit_formula_dirichlet_zeros_right_half", "named",
                 "the explicit formula for Σ Λ(n)χ(n), with the zeros to the right of 1/2 kept explicit"),
    # 6: from a size bound to zero-freeness (the archive's form: the ceiling and Landau's step)
    RemarkAnchor(6, 5, "Formalism.HC.ChebyshevInequalityOnWindows", "related",
                 "the ceiling Gm(x) ≤ x^(1/2 + (eD + eL + 7)ε) for large x in the windows"),
    RemarkAnchor(6, 2, "Deduction.zeroFree_of_rpow_window", "related",
                 "Landau's step: Gm(y) ≤ C·y^θ on windows [Y, Y^(1+δ)] for arbitrarily large Y gives no zeros above θ"),
    RemarkAnchor(6, 2, "UpperTheory.Comparison₂.formB", "related",
                 "the Landau form for every level: windows with Gm(x) ≤ x^θ give no zeros above θ"),
    # 7: periods and interlacing
    RemarkAnchor(7, 9, "PI.BesselPeriodGGP.fdegH", "named",
                 "a formal degree in the archive's Bessel-period (Gan–Gross–Prasad) development"),
    RemarkAnchor(7, 16, "GlobalTheory.WtInterlaceC.weights_top_grid", "named",
                 "the top weights interlace with the listed grid weights"),
    RemarkAnchor(7, 6, "Formalism.L2.DIV.BrJ.branching_interlacing_pairs", "named",
                 "branching gives interlacing pairs of weights"),
    RemarkAnchor(7, 18, "GlobalTheory.T.interlacing_signature_parity", "named",
                 "the parity of signatures for interlacing sequences"),
    # 8: the chain of theta lifts
    RemarkAnchor(8, 1, "GlobalTheory.EX.RankVal", "exact",
                 "the chain length m with √(xδ₁) ≤ m ≤ 2√(xδ₁): the remark's m ≍ √X"),
    RemarkAnchor(8, 15, "GlobalTheory.T.thetaChainStep_positive_scalar_standingHypotheses", "named",
                 "each step of the theta chain has a positive scalar"),
    RemarkAnchor(8, 15, "GlobalTheory.T.thetaLift_adjoint_scalarFormula_injective", "named",
                 "a theta lift's scalar formula and injective adjoint"),
    RemarkAnchor(8, 16, "GlobalTheory.T.finrank_levelFixedVectors_definiteUnitary_eq_prod", "named",
                 "level-fixed vectors of an automorphic representation of a definite unitary group"),
    RemarkAnchor(8, 16, "GlobalTheory.howeDualityReal_holds", "named", "Howe duality at the real places"),
    # 9: Chowla–Selberg, Weyl, Siegel mass
    RemarkAnchor(9, 10, "GlobalTheory.chowla_selberg_eta", "exact",
                 "the Chowla–Selberg formula, for discriminant −d with d > 4: (1/h)Σ_c log(4π Im τ_c |η(τ_c)|⁴) = "
                 "γ + log(2π/√d) − L′(1, χ)/L(1, χ)"),
    RemarkAnchor(9, 10, "GlobalTheory.chowla_selberg_discriminant", "exact",
                 "the Chowla–Selberg formula in terms of the discriminant g₂³ − 27g₃² of the CM lattices (d > 4)"),
    RemarkAnchor(9, 16, "GlobalTheory.T.classMean_log_norm_disc_chowlaSelberg", "named",
                 "the class mean of the log norm discriminant, by Chowla–Selberg"),
    RemarkAnchor(9, 18, "GlobalTheory.T.chowla_selberg_period", "named", "a CM period, by Chowla–Selberg"),
    RemarkAnchor(9, 11, "GlobalTheory.T.mean_log_period_conjugates_eq_chowlaSelberg", "named",
                 "the mean log period over conjugates equals the Chowla–Selberg value"),
    RemarkAnchor(9, 19, "GlobalTheory.WeylDimU.weyl_dimension", "exact",
                 "the Weyl dimension formula for U(k), for a Harish-Chandra parameter u: dimension = Vandermonde(u)/∏_{i<k} i!"),
    RemarkAnchor(9, 19, "GlobalTheory.T.termPairCountBound_of_siegelMassRatios", "named",
                 "a pair-count bound from Siegel mass ratios"),
    RemarkAnchor(9, 18, "GlobalTheory.T.local_mass_formula", "named", "a local mass formula"),
    RemarkAnchor(9, 9, "PI.UnitaryGroupMassFormula.CntFormula.R6.norm_mass_of_jordan", "named",
                 "a step of the mass formula for unitary groups"),
    RemarkAnchor(9, 6, "Formalism.L2.GlobalTheoryTheory.GenusMassVolumes.siegel_mass_ratio_family", "named",
                 "Siegel mass ratios for a family of Hermitian lattices"),
    # 10: valuations of the lifts
    RemarkAnchor(10, 10, "GlobalTheory.T.le_valuation_oddLevel_thetaConstant_integralExpansion", "related",
                 "a lower bound on the valuation of a theta constant's integral expansion at odd level"),
    # 11: towers (cyclotomic ℓ-towers; the archive's chapter 12 is the Iwasawa decomposition, not a tower)
    RemarkAnchor(11, 14, "GlobalTheory.T.cyclotomicTower_trace_almost_surjective", "related",
                 "the normalized trace along a cyclotomic ℓ-adic tower is almost surjective"),
    RemarkAnchor(11, 2, "UpperTheory.V.Z.Kato.Nb.kato_norm_compatible_cyclotomic_tower", "related",
                 "norm-compatible classes up a cyclotomic tower"),
    # 12: the seesaw, Bessel periods, Rallis
    RemarkAnchor(12, 15, "GlobalTheory.Core.Rk.Seesaw.seesaw_fubini", "named",
                 "the seesaw identity, by Fubini on a pair of dual groups"),
    RemarkAnchor(12, 1, "GlobalTheory.SeeSaw.LiftModel.idV_ne_bot", "named", "a seesaw lift model is nonzero"),
    RemarkAnchor(12, 2, "GlobalTheory.T.exists_seesaw_pair_of_theta_data", "named", "a seesaw pair from theta data"),
    RemarkAnchor(12, 2, "UpperTheory.Lit.Rallis.RallisIPProof.rallis_of_dm", "named",
                 "the Rallis inner product formula converges, from Siegel–Weil convergence"),
    RemarkAnchor(12, 13, "GlobalTheory.T.besselPeriodCorank_converges_column", "named",
                 "a Bessel period at corank converges, column by column"),
    RemarkAnchor(12, 10, "GlobalTheory.BesselPeriodCompare.haar_unique", "named",
                 "uniqueness of the Haar measure for comparing Bessel periods"),
    # 13: the slope inequality
    RemarkAnchor(13, 3, "Formalism.F.SlopeInequality", "exact",
                 "the slope inequality for Euclidean lattices: for discrete L ≠ 0 and M, an injective φ with ‖φ(x)‖ ≤ C‖x‖ "
                 "gives slope(L) ≤ μ_max(M) + log C"),
    RemarkAnchor(13, 3, "Formalism.HN.slope_inequality_general", "named",
                 "the slope inequality, proved through Harder–Narasimhan filtrations of lattices"),
    RemarkAnchor(13, 6, "Formalism.L2.GlobalTheoryTheory.TraceIntegrality.slope_inequality_family_four", "named",
                 "a slope inequality for a family, at level four"),
    RemarkAnchor(13, 4, "ReciprocityTheory.ChartRestriction.G.ArakelovGeometry.maDensity_gbPot", "related",
                 "the Monge–Ampère density of the Fubini–Study potential, in the Arakelov geometry"),
    # 14: the cost of the lifts
    RemarkAnchor(14, 3, "Formalism.LFunctionChainParameters.LChain.CostWindows", "related",
                 "the cost conditions on the chain's windows, in x, η and θ"),
    RemarkAnchor(14, 1, "GlobalTheory.CovHt.htCost", "related", "a height cost"),
    RemarkAnchor(14, 18, "GlobalTheory.T.cost_two_log_bound", "related", "a logarithmic bound on a cost at two"),
    RemarkAnchor(14, 16, "GlobalTheory.LowMainTerm.main_le_lowB", "related", "a main term below a lower bound"),
    # 15: integral structures
    RemarkAnchor(15, 16, "GlobalTheory.T.galois_descent_integral_structure", "related",
                 "Galois descent of an integral structure"),
    RemarkAnchor(15, 18, "GlobalTheory.T.local_order_stable_integral_structure", "related",
                 "a local order that stabilizes an integral structure"),
    # 16: Poincaré series and a GL₅ bound
    RemarkAnchor(16, 13, "GlobalTheory.T.coefficientPoincareSeries_isAutomorphic", "named",
                 "a coefficient Poincaré series is automorphic"),
    RemarkAnchor(16, 6, "Formalism.L2.SG.PoincareSeriesSquareIntegrable.poinc", "named", "the Poincaré series"),
    RemarkAnchor(16, 5, "Formalism.MainNotions.LocalBesselAndTopKernel.GL5LogLValueBoundByZeta", "related",
                 "a bound on a GL₅ log L-value by ζ"),
    RemarkAnchor(16, 2, "UpperTheory.V.Z.Tf.GaloisFromTraceFormula.runTh", "related",
                 "Galois information from a trace formula"),
    # 17: Galois cohomology, twisting, Bernoulli numbers
    RemarkAnchor(17, 2, "UpperTheory.V.Z.Win.Dn.exists_cm_field_twist_h1", "related",
                 "a CM-field twist for H¹ classes"),
    RemarkAnchor(17, 2, "UpperTheory.V.Bern.b_lprim", "related",
                 "L(1 − k, χ) = −B_{k,χ}/k for a Dirichlet character χ"),
    RemarkAnchor(17, 14, "GlobalTheory.CyclotomicTowerSubgroupInclusions.invariants_twist", "related",
                 "invariants of a twist along a cyclotomic tower"),
    # 18: covolumes, theta-series indices, congruences
    RemarkAnchor(18, 8, "GroundTheory.Heights₂.Heights.FiniteCovolume.AdelicCovolumeFinite.of_remaining", "named",
                 "finite adelic covolume"),
    RemarkAnchor(18, 11, "GlobalTheory.ThetaLatIndex.theta_lattice_index", "named",
                 "the index of a theta lattice is a power of a lattice index"),
    RemarkAnchor(18, 16, "GlobalTheory.T.siegel_weil_measure_of_congruent_form", "named",
                 "the Siegel–Weil measure of a congruent Hermitian form"),
    RemarkAnchor(18, 2, "GlobalTheory.HilbertThetaSeries.hilbertOne", "named", "a Hilbert theta series"),
    # 20: the final theorems
    RemarkAnchor(20, 20, "allChi", "exact", "EveryCharacter, as the final file states it"),
    RemarkAnchor(20, 20, "rhOfAll", "exact", "the Riemann hypothesis from EveryCharacter"),
    RemarkAnchor(20, 20, "LFunction_ne_zero_of_half_lt_re", "exact",
                 "L(s, χ) ≠ 0 for Re(s) > 1/2 for Dirichlet characters, the final statement"),
    RemarkAnchor(20, 2, "UpperTheory.EveryCharacter", "exact",
                 "EveryCharacter: L(s, χ) ≠ 0 for every Dirichlet character χ and Re(s) > 1/2, unless χ = 1 and s = 1"),
    RemarkAnchor(20, 2, "UpperTheory.FinalTheorems.everyCharacter", "exact", "the theorem EveryCharacter"),
)

# Chapters given a worked example because of an exact anchor whose numbers Eddie computes (facts.py).
EXAMPLES: tuple[int, ...] = (10,)  # chowla_selberg_eta, checked for d = 7, 11, 19

# False friends: words a chapter's Lean shares with a milestone that it does not mean. Given to the writer and R3.
CAUTIONS: dict[int, tuple[str, ...]] = {
    3: ("Milestone 19 (Behrend) is not part of the proof: the archive's BehrendSets lie outside the proof cone.",),
    12: ("'Iwasawa' in this chapter is the Iwasawa decomposition of a group (G = NAK); it is not the Iwasawa tower "
         "of milestones 11 and 19.",),
    16: ("'Metaplectic' in this chapter refers to the Weil (oscillator) representation; the archive never names "
         "the sixfold cover of GL₅ from milestone 16.",),
    17: ("'Metaplectic' in this chapter refers to the Weil (oscillator) representation; the archive never names "
         "the sixfold cover of GL₅ from milestone 16.",),
    18: ("GGPS here (GGPS.ggps_bound) is Gelfand–Graev–Piatetski-Shapiro, not the Gan–Gross–Prasad periods of "
         "milestone 7.",),
}
