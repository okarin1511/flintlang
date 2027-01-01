# flint: native
# flint: no-rerun
# Single inheritance: overriding through a chain, super() at several levels, class constants a
# subclass redefines, lists of base-class objects calling each object's own method, isinstance,
# and __repr__ / __str__ / __lt__ inherited from a base.
class Animal:
    SOUND = "..."
    LEGS = 4

    def __init__(self, name, age):
        self.name = name
        self.age = age
        self.log = []

    def speak(self):
        return f"{self.name} says {self.SOUND}"

    def describe(self):
        return f"{self.name} ({self.age}) on {self.LEGS} legs: {self.speak()}"

    def birthday(self, years=1):
        self.age += years
        self.log.append(self.age)
        return self

    def kind(self):
        return "animal"

    def __repr__(self):
        return f"{self.kind()}:{self.name}"

    def __lt__(self, other):
        return self.age < other.age


class Dog(Animal):
    SOUND = "woof"

    def __init__(self, name, age, trick):
        super().__init__(name, age)
        self.trick = trick

    def kind(self):
        return "dog"

    def speak(self):
        return super().speak() + "!"


class Puppy(Dog):
    def __init__(self, name):
        super().__init__(name, 0, "roll")
        self.log.append(-1)

    def kind(self):
        return "puppy/" + super().kind()

    def speak(self):
        return super().speak().upper()

    def birthday(self, years=1):
        super().birthday(years)
        self.trick += "+"
        return self


class Bird(Animal):
    LEGS = 2
    SOUND = "tweet"

    def kind(self):
        return "bird"

    def __str__(self):
        return "a bird called " + self.name


class Parrot(Bird):
    def __init__(self, name, age, words):
        super().__init__(name, age)
        self.words = words

    def speak(self):
        return self.name + " says " + ", ".join(self.words)


zoo = [Animal("generic", 3), Dog("rex", 5, "sit"), Puppy("bit"), Bird("tweety", 2), Parrot("polly", 40, ["hi", "bye"])]
for a in zoo:
    print(a.describe())
    print(repr(a), str(a), a, isinstance(a, Dog), isinstance(a, Bird), isinstance(a, Animal),
          isinstance(a, (Puppy, Parrot)), isinstance(a, object), isinstance(a, int))
print(zoo)
print(sorted(zoo), min(zoo), max(zoo))
print([a.kind() for a in sorted(zoo, reverse=True)])
print(zoo[1] < zoo[2], zoo[2] > zoo[4], zoo[0] == zoo[0], zoo[0] == zoo[1], zoo[3] != zoo[4], zoo[2] is zoo[2])

p = Puppy("fido")
d: Dog = p
a: Animal = d
a.birthday().birthday(2)
print(p.age, p.log, p.trick, d.trick, a.age, a is p, d.SOUND, a.SOUND, Dog.SOUND, Puppy.LEGS)
print(a.speak(), d.speak(), Parrot("x", 1, []).speak())
for x in zoo:
    x.birthday(10)
print([x.age for x in zoo], [x.log for x in zoo])

birds = [b for b in zoo if isinstance(b, Bird)]
print(birds, [b.LEGS for b in birds], [str(b) for b in birds])
dogs = {d.name: d for d in zoo if isinstance(d, Dog)}
print(sorted(dogs), dogs["bit"].age, [v.speak() for v in dogs.values()])

pick = Dog("a", 1, "x") if len(zoo) > 3 else Puppy("b")
pick2 = Bird("c", 2) if len(zoo) > 9 else Parrot("d", 3, ["w"])
print(pick, pick2, pick2.speak(), [pick, pick2])
