/**
 * Hand-picked facts and starter threads for the sign-in and home pages. Every claim is ours; every `quote` is an
 * exact extract of the named English Wikipedia article (CC BY-SA), with … where words are left out.
 */
export const FACTS = [
  { claim: 'A year on Mercury lasts about 88 Earth days.', title: 'Mercury (planet)', quote: 'It takes 87.969 Earth days to complete an orbit.', ask: 'Why is a year on Mercury so short?' },
  { claim: 'A day on Venus is longer than its year.', title: 'Venus', quote: '…Venusian sidereal day, 243 Earth days, lasts longer than a Venusian year…', ask: 'Why does Venus rotate so slowly?' },
  { claim: 'Saturn is less dense than water.', title: 'Saturn', quote: 'Saturn is the only planet of the Solar System that is less dense than water…', ask: 'Why is Saturn less dense than water?' },
  { claim: 'A volcano on Mars is 2.5 times as high as Everest.', title: 'Olympus Mons', quote: '…about 2.5 times the elevation of Mount Everest above sea level.', ask: 'Why did Olympus Mons on Mars grow so tall?' },
  { claim: 'Two space probes carry greetings in 55 languages.', title: 'Voyager Golden Record', quote: '…spoken greetings in 55 ancient and modern languages…', ask: 'What is on the Voyager Golden Record?' },
  { claim: 'Sunlight takes eight minutes to reach us.', title: 'Sunlight', quote: 'Sunlight takes about 8.3 minutes to reach Earth from the surface of the Sun.', ask: 'How does sunlight travel from the Sun to Earth?' },
  { claim: 'Seen from the air, a rainbow can be a full circle.', title: 'Rainbow', quote: '…when flying, if there is enough mist they can be seen as full circles.', ask: 'Why do we usually see only half of a rainbow?' },
  { claim: 'Among 23 people, two probably share a birthday.', title: 'Birthday problem', quote: '…only 23 people are needed for that probability to exceed 50%.', ask: 'Why are 23 people enough for a shared birthday?' },
  { claim: 'A Möbius strip has only one side.', title: 'Möbius strip', quote: '…when embedded into Euclidean space, the Möbius strip has only one side.', ask: 'What makes a Möbius strip one-sided?' },

  { claim: 'An octopus has three hearts.', title: 'Octopus', quote: 'They have three hearts…', ask: 'Why does an octopus need three hearts?' },
  { claim: 'Wombats leave cube-shaped droppings.', title: 'Wombat', quote: 'Wombats leave distinctive cube-shaped faeces.', ask: 'Why are wombat droppings cube-shaped?' },
  { claim: 'Butterflies taste with their feet.', title: 'Butterfly', quote: 'Taste receptors are located on the palps and on the feet.', ask: 'How do butterflies taste with their feet?' },
  { claim: 'Sea otters have the densest fur of any animal.', title: 'Sea otter', quote: '…its fur is the densest of any animal.', ask: 'Why do sea otters need such dense fur?' },
  { claim: 'Flamingos turn pink because of what they eat.', title: 'Flamingo', quote: 'The pink or reddish colour of flamingos comes from carotenoids in their diet…', ask: 'What in their food turns flamingos pink?' },
  { claim: 'Under its white fur, a polar bear has black skin.', title: 'Polar bear', quote: 'The polar bear is white or yellowish-furred with black skin…', ask: 'Why do polar bears look white if their skin is black?' },
  { claim: 'Cats cannot taste sweetness.', title: 'Cat', quote: '…leaving them with no ability to taste sweetness.', ask: 'Why can cats not taste sweetness?' },
  { claim: 'Male seahorses carry the eggs.', title: 'Seahorse', quote: 'The male carries the eggs for 9 to 45 days…', ask: 'Why do male seahorses carry the eggs?' },
  { claim: 'Tardigrades can survive in outer space.', title: 'Tardigrade', quote: 'They have survived exposure to outer space.', ask: 'How do tardigrades survive in outer space?' },
  { claim: 'A whole forest in Utah is one single tree.', title: 'Pando (tree)', quote: '…genetically identical parts of a single tree connected by a root system…', ask: 'How did Pando become a forest made of one tree?' },
  { claim: 'A banana is a berry.', title: 'Banana', quote: '…an elongated, edible fruit that is botanically a berry…', ask: 'Why is a banana a berry but a strawberry is not?' },
  { claim: 'Vanilla comes from an orchid.', title: 'Vanilla', quote: 'Vanilla is a spice derived from orchids of the genus Vanilla…', ask: 'How does an orchid become vanilla?' },
  { claim: 'Stored well, honey does not spoil.', title: 'Honey', quote: '…when properly stored, honey therefore does not spoil.', ask: 'Why does honey not spoil?' },

  { claim: 'Lake Baikal is the deepest lake on Earth.', title: 'Lake Baikal', quote: 'Lake Baikal is a rift lake and the deepest lake in the world.', ask: 'How did Lake Baikal become so deep?' },
  { claim: 'Antarctica is a desert.', title: 'Antarctica', quote: 'Antarctica is a polar desert with little precipitation.', ask: 'Why is Antarctica a desert?' },
  { claim: 'Istanbul lies on two continents.', title: 'Istanbul', quote: 'Geographically divided between two continents…', ask: 'How did Istanbul grow across two continents?' },

  { claim: 'The Mona Lisa has no visible eyebrows.', title: 'Mona Lisa', quote: 'Mona Lisa has no clearly visible eyebrows or eyelashes…', ask: 'Why does the Mona Lisa have no eyebrows?' },
  { claim: 'Vermeer’s girl was never meant to be a portrait.', title: 'Girl with a Pearl Earring', quote: 'The painting is a tronie … that was not meant to be a portrait.', ask: 'What is a tronie, and why did Vermeer paint one?' },
  { claim: 'Kintsugi repairs broken pottery with gold.', title: 'Kintsugi', quote: '…mending the areas of breakage with urushi lacquer dusted or mixed with powdered gold…', ask: 'What is the idea behind kintsugi?' },
  { claim: 'Ultramarine means “beyond the sea”.', title: 'Ultramarine', quote: 'The name derives from Middle Latin ultramarinus, literally “beyond the sea”…', ask: 'Why was ultramarine such a precious colour?' },
  { claim: 'An ancient purple dye came from sea snails.', title: 'Tyrian purple', quote: 'Tyrian purple is a pigment made from the mucus of several species of murex snail.', ask: 'How was Tyrian purple made from sea snails?' },
  { claim: 'The colour orange is named after the fruit.', title: 'Orange (colour)', quote: 'It is named after the fruit of the same name.', ask: 'What was the colour orange called before the fruit arrived?' },
  { claim: 'One famous piece of music has no notes to play.', title: '4′33″', quote: '…the score instructs performers not to play their instruments throughout the three movements.', ask: 'Why did John Cage write a silent piece of music?' },
  { claim: 'The piano is named for playing soft and loud.', title: 'Piano', quote: '…a shortened form of the Italian pianoforte … (“harpsichord with soft and loud”).', ask: 'How did the piano get its name?' },
  { claim: 'You play a theremin without touching it.', title: 'Theremin', quote: 'The theremin is distinguished … in that it is played without physical contact.', ask: 'How does a theremin make sound without being touched?' },

  { claim: 'The Rosetta Stone repeats itself three times.', title: 'Rosetta Stone', quote: '…inscribed with three versions of a decree issued in 196 BC…', ask: 'How did the Rosetta Stone help scholars read hieroglyphs?' },
  { claim: 'Ancient Greeks built an analogue computer.', title: 'Antikythera mechanism', quote: 'It is the oldest known example of an analogue computer.', ask: 'What could the Antikythera mechanism calculate?' },
  { claim: 'Cocoa beans were once used as money.', title: 'Cocoa bean', quote: 'The cocoa bean was a common currency throughout Mesoamerica before the Spanish conquest.', ask: 'What could you buy with cocoa beans in Mesoamerica?' },
  { claim: 'The sandwich is named after an earl.', title: 'Sandwich', quote: 'The sandwich is named after John Montagu, 4th Earl of Sandwich…', ask: 'How did the Earl of Sandwich give his name to a snack?' },
  { claim: 'The first jigsaw puzzles were maps.', title: 'Jigsaw puzzle', quote: '…produced by mounting maps on sheets of hardwood and cutting along national boundaries…', ask: 'Why were the first jigsaw puzzles made from maps?' },

  { claim: 'Bluetooth is named after a Danish king.', title: 'Bluetooth', quote: 'It was the epithet of King Harald Bluetooth, who united the disparate Danish tribes…', ask: 'Why is Bluetooth named after a Danish king?' },
  { claim: 'Python is named after Monty Python.', title: 'Python (programming language)', quote: 'Python’s name is inspired by the British comedy group Monty Python…', ask: 'How did the Python programming language get its name?' },
  { claim: 'Lego comes from the Danish for “play well”.', title: 'Lego', quote: '…derived from the Danish phrase leg godt … which means ‘play well’.', ask: 'How did Lego begin?' },
  { claim: 'A melted candy bar inspired the microwave oven.', title: 'Microwave oven', quote: '…started to melt a candy bar he had in his pocket.', ask: 'How did a candy bar lead to the microwave oven?' },
  { claim: 'Chewing gum was the first item sold by UPC code.', title: 'Universal Product Code', quote: 'The first UPC-marked item ever to be scanned at a retail checkout … chewing gum…', ask: 'How did barcodes arrive in supermarkets?' },
  { claim: 'Post-it notes began with a glue that was too weak.', title: 'Post-it note', quote: '…attempted to develop a super-strong adhesive. Instead, he accidentally created a “low-tack”…', ask: 'How did a weak glue become the Post-it note?' },
]

/** A question and four articles that lead from one to the next. */
export const THREADS = [
  { q: 'How did a silk loom lead to the computer?', titles: ['Jacquard machine', 'Punched card', 'Analytical engine', 'Ada Lovelace'] },
  { q: 'Why did tulips crash an economy?', titles: ['Tulip', 'Dutch Golden Age', 'Tulip mania', 'Economic bubble'] },
  { q: 'What does a cat have to do with quantum physics?', titles: ['Erwin Schrödinger', 'Quantum superposition', 'Schrödinger’s cat', 'Many-worlds interpretation'] },
  { q: 'How did a coffee house become an insurance giant?', titles: ['Coffee', 'Coffeehouse', 'Lloyd’s Coffee House', 'Lloyd’s of London'] },
  { q: 'How did a Viking king get into your headphones?', titles: ['Runes', 'Harald Bluetooth', 'Bluetooth', 'Headphones'] },
  { q: 'How did Japanese prints change Van Gogh?', titles: ['Ukiyo-e', 'Hokusai', 'Japonisme', 'Vincent van Gogh'] },
  { q: 'How did one stone unlock ancient Egypt?', titles: ['Rosetta Stone', 'Jean-François Champollion', 'Egyptian hieroglyphs', 'Book of the Dead'] },
  { q: 'Can a butterfly change the weather?', titles: ['Edward Norton Lorenz', 'Butterfly effect', 'Chaos theory', 'Fractal'] },
  { q: 'How do birds find their way across the world?', titles: ['Arctic tern', 'Bird migration', 'Magnetoreception', 'Earth’s magnetic field'] },
  { q: 'How did a sea snail dress emperors in purple?', titles: ['Bolinus brandaris', 'Tyrian purple', 'Toga', 'Roman emperor'] },
  { q: 'How was Neptune found with pen and paper?', titles: ['Uranus', 'Urbain Le Verrier', 'Neptune', 'Triton (moon)'] },
  { q: 'Did the ancient Greeks build a computer?', titles: ['Antikythera wreck', 'Antikythera mechanism', 'Orrery', 'Planetarium'] },
  { q: 'Why does the calendar need leap years?', titles: ['Julian calendar', 'Tropical year', 'Leap year', 'Gregorian calendar'] },
  { q: 'How did the harpsichord turn into the piano?', titles: ['Harpsichord', 'Bartolomeo Cristofori', 'Piano', 'Frédéric Chopin'] },
  { q: 'Why do bees build with hexagons?', titles: ['Honey bee', 'Honeycomb', 'Hexagon', 'Tessellation'] },
]
