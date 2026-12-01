# Four classical proofs in four beats

These are benchmarks of style and rigour only. They are textbook mathematics, not statements of the archive: the tags use invented `Example.` names, and nothing here may be cited, quoted or reused as content. What to take from them is the shape. Every proof says what it starts from (Setup), names the one idea that makes it work (Key trick), shows why that idea gives the conclusion with no step left to the reader (Why it closes), and says what the result hands to whoever uses it next (Hands on).

## Example 1: Euclid, infinitely many primes

**Theorem 1.** [[lean:Example.exists_prime_not_mem]] For every finite list of primes $p_1, \dots, p_k$ there is a prime $q$ with $q \notin \{p_1, \dots, p_k\}$.

**Setup.** Let $N = p_1 \cdots p_k + 1$. Then $N \ge 2$, so $N$ has a prime factor $q$: its least divisor greater than $1$.

**Key trick.** Adding $1$ makes $N$ leave remainder $1$ on division by every $p_i$.

**Why it closes.** If $q = p_i$ for some $i$, then $q$ divides both $N$ and $p_1 \cdots p_k$, hence their difference $1$. No prime divides $1$. So $q$ is a prime outside the list. ∎

**Hands on.** The step is constructive: from any finite list it produces a new prime. So no finite list of primes is complete, which is the form later arguments use.

## Example 2: the square root of two is irrational

**Theorem 2.** [[lean:Example.sqrt_two_irrational]] There are no integers $a, b$ with $b \ne 0$ and $a^2 = 2b^2$.

**Setup.** Suppose there are. Dividing $a$ and $b$ by $\gcd(a, b)$ keeps the equation, so assume $\gcd(a, b) = 1$.

**Key trick.** Squaring preserves parity: an odd number $2k + 1$ has the odd square $4k^2 + 4k + 1$. So an even square has an even root.

**Why it closes.** $a^2 = 2b^2$ is even, so $a = 2c$. Then $4c^2 = 2b^2$, so $b^2 = 2c^2$ is even, and $b$ is even by the same trick. Now $2$ divides $\gcd(a, b) = 1$, which is impossible. ∎

**Hands on.** $\sqrt{2}$ is not a ratio of integers. The pattern, reduce to lowest terms and then show the reduced pair is still reducible, is descent: it works wherever a size can only shrink finitely often.

## Example 3: Euler's product

**Theorem 3.** [[lean:Example.zeta_eulerProduct]] For every $s \in \mathbb{C}$ with $\sigma = \operatorname{Re}(s) > 1$,

$$
\sum_{n \ge 1} n^{-s} = \prod_{p} \frac{1}{1 - p^{-s}}.
$$

**Setup.** Since $\sigma > 1$, the sum converges absolutely: $\sum_n |n^{-s}| = \sum_n n^{-\sigma} < \infty$. Each factor is a geometric series, $(1 - p^{-s})^{-1} = \sum_{k \ge 0} p^{-ks}$, because $|p^{-s}| = p^{-\sigma} < 1$.

**Key trick.** Multiply the series for the primes $p \le x$. By unique factorisation, every $n$ whose prime factors are all at most $x$ appears exactly once.

**Why it closes.** So the product over $p \le x$ differs from the full sum by at most $\sum_{n > x} n^{-\sigma}$, the tail of a convergent series, which tends to $0$ as $x \to \infty$. ∎

**Hands on.** A sum over integers equals a product over primes, so analytic facts about $\zeta$ become facts about primes. The product has no zero factor and converges absolutely, so $\zeta(s) \ne 0$ for $\operatorname{Re}(s) > 1$; zeros can only lie where the product stops converging.

## Example 4: multiplicity bounds a count

**Lemma 4.** [[lean:Example.card_le_degree_div_multiplicity]] Let $f$ be a nonzero polynomial of degree $D$ over a field, let $M \ge 1$, and let $S$ be a finite set of points at each of which $f$ vanishes to order at least $M$. Then $|S| \le D / M$.

**Setup.** Vanishing to order at least $M$ at $a$ means that $(x - a)^M$ divides $f$.

**Key trick.** Distinct points give pairwise coprime factors, so the product $\prod_{a \in S} (x - a)^M$ divides $f$. Each point counts $M$ times.

**Why it closes.** A nonzero polynomial has degree at least that of any divisor, so $M \cdot |S| \le D$. ∎

**Hands on.** Counting becomes construction: to bound a set of points, build a nonzero auxiliary function of small degree that vanishes to high order at every one of them, and the bound improves as $M$ grows. This is the counting step of Stepanov's method for curves over finite fields. Order of vanishing is tested with derivatives; where there are none, multiplicity has to be produced another way.
