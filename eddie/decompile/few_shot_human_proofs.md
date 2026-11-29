# How a mathematician writes it: five short proofs

These examples show style only: prose and notation working together, every hypothesis stated, every step justified, and each formal statement tagged with the declaration it comes from. The tags here use invented `Example.` names; a chapter must cite only names from its own source.

## Example 1: a proof by contradiction (number theory)

**Theorem 1.** [[lean:Example.sqrt_two_irrational]] There are no integers $a, b$ with $b \neq 0$ and $a^2 = 2b^2$. Equivalently, $\sqrt{2} \notin \mathbb{Q}$.

**Proof.** Suppose, for a contradiction, that $a, b \in \mathbb{Z}$, $b \neq 0$ and $a^2 = 2b^2$. Dividing $a$ and $b$ by $\gcd(a, b)$ keeps the equation, so we may assume $\gcd(a, b) = 1$.

1. The equation $a^2 = 2b^2$ says that $a^2$ is even.
2. If $a$ were odd, say $a = 2k + 1$, then $a^2 = 4k^2 + 4k + 1$ would be odd. Hence $a$ is even: $a = 2c$ for some $c \in \mathbb{Z}$.
3. Substituting, $4c^2 = 2b^2$, so $b^2 = 2c^2$ is even, and by the argument of step 2, $b$ is even.
4. Then $2 \mid a$ and $2 \mid b$, so $2 \mid \gcd(a, b) = 1$, which is impossible.

So no such $a, b$ exist. ∎

## Example 2: a direct computation (summation)

**Proposition 2.** [[lean:Example.sum_range_id]] For every $n \in \mathbb{N}$,

$$
\sum_{k=1}^{n} k = \frac{n(n+1)}{2}.
$$

**Proof.** Write $S = \sum_{k=1}^{n} k$. Adding the sum to itself in reverse order pairs the $k$-th term with the $(n+1-k)$-th:

$$
2S = \sum_{k=1}^{n} \bigl(k + (n + 1 - k)\bigr) = \sum_{k=1}^{n} (n + 1) = n(n + 1).
$$

Dividing by $2$ gives $S = \tfrac{n(n+1)}{2}$. ∎

## Example 3: induction with a chain of inequalities

**Lemma 3.** [[lean:Example.lt_two_pow]] For every $n \in \mathbb{N}$ we have $n < 2^n$.

**Proof.** By induction on $n$.

- Base case $n = 0$: $0 < 1 = 2^0$.
- Inductive step: assume $n < 2^n$ for some $n \in \mathbb{N}$. Since both sides are integers, $n + 1 \le 2^n$, and since $2^n \ge 1$,

$$
n + 1 \le 2^n < 2^n + 2^n = 2^{n+1}.
$$

So $n + 1 < 2^{n+1}$, which completes the induction. ∎

## Example 4: sets, quantifiers and the contrapositive

**Definition 4.** [[lean:Example.DirichletCharacter]] For an integer $N \ge 1$, a Dirichlet character modulo $N$ is a map $\chi : \mathbb{Z} \to \mathbb{C}$ such that for all $m, n \in \mathbb{Z}$: $\chi(mn) = \chi(m)\chi(n)$, $\chi(n + N) = \chi(n)$, $\chi(1) = 1$, and $\chi(n) = 0$ whenever $\gcd(n, N) > 1$.

**Proposition 5.** [[lean:Example.ne_zero_iff_coprime]] Let $\chi$ be a Dirichlet character modulo $N$. Then for every $n \in \mathbb{Z}$,

$$
\chi(n) \neq 0 \iff \gcd(n, N) = 1.
$$

**Proof.** ($\Rightarrow$) We prove the contrapositive. If $\gcd(n, N) > 1$, then $\chi(n) = 0$ by Definition 4.

($\Leftarrow$) Let $n \in \mathbb{Z}$ with $\gcd(n, N) = 1$. Then $n$ is invertible modulo $N$: there is $m \in \mathbb{Z}$ with $mn \equiv 1 \pmod{N}$. By periodicity and multiplicativity,

$$
\chi(m)\,\chi(n) = \chi(mn) = \chi(1) = 1,
$$

so $\chi(n) \neq 0$. ∎

## Example 5: an analytic lemma, and how to narrate a formal reduction

**Theorem 6.** [[lean:Example.zeta_ne_zero_of_one_lt_re]] Let $s \in \mathbb{C}$ with $\sigma = \operatorname{Re}(s) > 1$. Then $\zeta(s) \neq 0$.

Here $\zeta(s) = \sum_{n \ge 1} n^{-s}$ for $\operatorname{Re}(s) > 1$ (the library definition [[lean:Example.riemannZeta]]), and we write $s = \sigma + it$ with $\sigma, t \in \mathbb{R}$.

**Proof.**

1. For each prime $p$ we have $|p^{-s}| = p^{-\sigma} < 1$, so $(1 - p^{-s})^{-1} = \sum_{k \ge 0} p^{-ks}$.
2. Because $\sum_{n \ge 1} |n^{-s}| = \sum_{n \ge 1} n^{-\sigma} < \infty$, unique factorization lets us multiply these series over the primes and rearrange, which gives the absolutely convergent Euler product [[lean:Example.eulerProduct]]:

$$
\zeta(s) = \prod_{p} \frac{1}{1 - p^{-s}}.
$$

3. For every $x \ge 2$, expanding the product over the primes $p \le x$ gives a sum over some of the $n \ge 1$, so

$$
\Bigl|\prod_{p \le x} \bigl(1 - p^{-s}\bigr)\Bigr| \le \prod_{p \le x} \bigl(1 + p^{-\sigma}\bigr) \le \sum_{n \ge 1} n^{-\sigma} = \zeta(\sigma).
$$

Hence every partial product of step 2 has absolute value at least $1/\zeta(\sigma)$, and letting $x \to \infty$ gives $|\zeta(s)| \ge 1/\zeta(\sigma) > 0$. ∎

When the formal proof is a single application, say so plainly and name each piece. Suppose the source read `theorem Example.main : Example.Goal := Example.reduce Example.allCases`. Then write:

**Theorem 7.** [[lean:Example.main]] (the statement of `Example.Goal`, written out in symbols)

**Proof.** This is [[lean:Example.reduce]], which turns the hypothesis $\forall \chi,\ P(\chi)$ into the goal, applied to [[lean:Example.allCases]], which proves that hypothesis (Theorem 3 of Chapter 2). Nothing else is needed. ∎
