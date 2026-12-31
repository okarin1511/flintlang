import numpy as np

def main():
    N, DAYS, P, INFECTIOUS_DAYS, SEED = 300, 200, 0.2, 7, 42
    rng = np.random.default_rng(SEED)

    S, I, R = 0, 1, 2
    state = np.zeros((N, N), dtype=np.int8)
    days_infected = np.zeros((N, N), dtype=np.int16)

    # 5 initial infected: centre cell plus its 4 neighbours
    c = N // 2
    for dx, dy in [(0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)]:
        state[c + dx, c + dy] = I

    peak, peak_day = int((state == I).sum()), 0

    for day in range(1, DAYS + 1):
        infected = state == I
        # each infected person tries each of 4 neighbours independently (P each)
        new = np.zeros_like(infected)
        for axis, shift in [(0, 1), (0, -1), (1, 1), (1, -1)]:
            attempt = rng.random((N, N)) < P  # attempt originating at each infected cell
            src = infected & attempt
            moved = np.roll(src, shift, axis=axis)
            # remove wrap-around
            if axis == 0:
                moved[0 if shift == 1 else -1, :] = False
            else:
                moved[:, 0 if shift == 1 else -1] = False
            new |= moved
        new &= state == S

        days_infected[infected] += 1
        state[infected & (days_infected >= INFECTIOUS_DAYS)] = R
        state[new] = I

        n_inf = int((state == I).sum())
        if n_inf > peak:
            peak, peak_day = n_inf, day

    never = int((state == S).sum())
    print(f"Seed: {SEED}")
    print(f"Peak infected: {peak} on day {peak_day}")
    print(f"Never infected: {never} of {N * N}")


if __name__ == "__main__":
    main()
