# fprime-to-xtce

Convert F-Prime command and telemetry dictionaries into XTCE format. This function creates the YAMCS dialect of XTCE.

## Installation

```bash
pip install -e .
```

## Run

To run this conversion script, use the following:

```bash
fprime-to-xtce </path/to/fprime/dictionary> -o </path/to/xtce/dictionary>
```

The output is validated against the XTCE schema, and checked for types that are used but not defined. If there are
errors, they are printed and the exit code is 1.

## Events

F Prime events are a construct above XTCE containers. These are represented and handled in the the consuming tools (e.g. YAMCS).

## Range Types

An F Prime range type becomes the XTCE type of its base type with a `ValidRange` (telemetry) or `ValidRangeSet`
(commands).

XTCE valid range bounds are signed 64-bit values. A `U64` range that admits values above 2^63 - 1 has its bounds written
as the signed values of the same bits, e.g. 2^64 - 1 as `-1`. **This works only in YAMCS for now**, which compares the
bounds of unsigned types as unsigned. An XML comment in each such type says so. YAMCS error messages show the signed
values.

An inclusive infinite bound on a float range is omitted, as it limits nothing. An exclusive one becomes the largest
finite value of the base type.

## Vector Types

An F Prime vector is serialized as its size followed by that many elements.

- A channel or command argument that is a vector becomes two items: `<name>_size` and `<name>`, a
  dynamically sized array.
- A vector held by another type (struct member, array element, vector element) becomes an aggregate with the members
  `size` and `items`. This nests to any depth.

Command values for a nested vector are given as `{"items": [...]}`; `size` is filled in from the list.

Telemetry with nested vectors needs YAMCS with the `fprime-yamcs` plugin, whose `FprimeVectorSizeDecoder` decodes each
`size` member. The generated parameter `fprime_vector_size` is internal to that decoder: it holds the last size decoded. Known limitations in YAMCS 5.14.2:

- A telemetry packet holding an empty nested vector is dropped: the YAMCS parameter archive fails on an empty array
  within a value. Vectors that are channels themselves may be empty.
- An empty vector channel of enumerations or booleans is shown as invalid, with its size of 0.
- The `size` member of a nested vector in telemetry is shown as text.
- Vectors of more than 10000 elements need the YAMCS processor option `maxArraySize` raised.
- A command value nested two or more levels below an array must be given as JSON text, e.g. a vector of vectors as
  `{"items": ["{\"items\": [1, 2]}"]}`.

## License

Apache 2.0 License - see [LICENSE](LICENSE) for details.
