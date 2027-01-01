"""A predator-prey simulation over a class hierarchy: plants grow, herbivores graze and breed,
carnivores hunt. Every creature is an Entity; each step calls its own class's update(), subclasses
extend their base's behaviour through super(), and the world sorts and counts them by class.

    flint run examples/classes/ecosystem.py [steps]      (python3 gives the same output)
"""
import sys


class Rng:
    """A small linear congruential generator, so the run is the same everywhere."""

    def __init__(self, seed):
        self.state = seed

    def next(self, n):
        self.state = (self.state * 1103515245 + 12345) % 2147483648
        return (self.state >> 16) % n


class Entity:
    KIND = "entity"
    MAX_AGE = 100

    def __init__(self, x, y, energy):
        self.x = x
        self.y = y
        self.energy = energy
        self.age = 0
        self.alive = True

    def update(self, world):
        self.age += 1
        if self.age > self.MAX_AGE or self.energy <= 0:
            self.alive = False

    def value(self):
        return self.energy

    def __repr__(self):
        return f"{self.KIND}@({self.x},{self.y}) e={self.energy}"

    def __lt__(self, other):
        return self.energy < other.energy


class Plant(Entity):
    KIND = "plant"
    MAX_AGE = 60

    def update(self, world):
        self.energy += 2
        super().update(world)


class Animal(Entity):
    KIND = "animal"
    SPEED = 1
    COST = 1
    BIRTH = 40

    def __init__(self, x, y, energy):
        super().__init__(x, y, energy)
        self.children = 0

    def move(self, world):
        self.x = (self.x + world.rng.next(2 * self.SPEED + 1) - self.SPEED) % world.size
        self.y = (self.y + world.rng.next(2 * self.SPEED + 1) - self.SPEED) % world.size

    def eat(self, world):
        return 0

    def offspring(self, world):
        return Animal(self.x, self.y, 10)

    def update(self, world):
        self.move(world)
        self.energy += self.eat(world) - self.COST
        if self.energy > self.BIRTH:
            self.energy //= 2
            self.children += 1
            world.born.append(self.offspring(world))
        super().update(world)

    def value(self):
        return super().value() + 5 * self.children


class Herbivore(Animal):
    KIND = "herbivore"
    MAX_AGE = 50
    BIRTH = 24

    def eat(self, world):
        best = world.food_at(self.x, self.y)
        if best >= 0:
            p = world.plants[best]
            bite = min(p.energy, 6)
            p.energy -= bite
            return bite
        return 0

    def offspring(self, world):
        return Herbivore(self.x, self.y, 12)


class Carnivore(Animal):
    KIND = "carnivore"
    SPEED = 2
    COST = 2
    BIRTH = 60
    MAX_AGE = 80

    def eat(self, world):
        gained = 0
        for a in world.animals:
            if a.alive and isinstance(a, Herbivore) and a.x == self.x and a.y == self.y:
                a.alive = False
                gained += a.energy // 2 + 5
        return gained

    def offspring(self, world):
        return Carnivore(self.x, self.y, 20)


class Scavenger(Carnivore):
    KIND = "scavenger"
    SPEED = 1

    def eat(self, world):
        return super().eat(world) + world.rng.next(3)


class World:
    def __init__(self, size, seed):
        self.size = size
        self.rng = Rng(seed)
        self.plants = []
        self.animals = []
        self.born = []
        self.grid = {}

    def food_at(self, x, y):
        return self.grid.get(x * self.size + y, -1)

    def step(self):
        self.grid = {}
        for i, p in enumerate(self.plants):
            if p.alive and p.energy > 0:
                self.grid[p.x * self.size + p.y] = i
        self.born = []
        for p in self.plants:
            p.update(self)
        for a in self.animals:
            if a.alive:
                a.update(self)
        self.plants = [p for p in self.plants if p.alive]
        self.animals = [a for a in self.animals if a.alive] + self.born
        while len(self.plants) < self.size * 12:
            self.plants.append(Plant(self.rng.next(self.size), self.rng.next(self.size), 5))


def census(things):
    counts = {}
    for t in things:
        counts[t.KIND] = counts.get(t.KIND, 0) + 1
    return sorted(counts.items())


def main():
    steps = int(sys.argv[1]) if len(sys.argv) > 1 else 400
    w = World(24, 7)
    for i in range(300):
        w.plants.append(Plant(w.rng.next(24), w.rng.next(24), 10))
    for i in range(120):
        w.animals.append(Herbivore(w.rng.next(24), w.rng.next(24), 20))
    for i in range(4):
        w.animals.append(Carnivore(w.rng.next(24), w.rng.next(24), 40))
    for i in range(2):
        w.animals.append(Scavenger(w.rng.next(24), w.rng.next(24), 40))
    for t in range(steps):
        w.step()
        if t % 100 == 0:
            print(t, len(w.plants), len(w.animals), census(w.animals))
    everyone = w.plants + w.animals
    print("final", census(everyone))
    print("strongest", sorted(w.animals)[-3:] if w.animals else [])
    print("total value", sum(e.value() for e in everyone))
    print("hunters", sum(1 for a in w.animals if isinstance(a, Carnivore)))


main()
