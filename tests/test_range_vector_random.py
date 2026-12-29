"""Randomized test of the conversion of F Prime range and vector types nested in every other type

Each round builds a random dictionary, converts it, and reads packets through the generated XTCE with a small reader that
follows YAMCS: the values read must be those that were serialized, and only values outside a range may be flagged. The
command arguments that are ranges are checked in the same way. Other arguments are only checked to be valid XTCE.

The seed is new for each run and printed on failure. Set FPRIME_XTCE_TEST_SEED to that value to repeat the run.

Copyright (c) 2026 LeStarch. All rights reserved.

This software is Licensed under the Apache 2.0 License. See LICENSE for details.
"""

import json
import os
import random
import re
import struct
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from fprime_xtce.__main__ import main

XTCE_NS = "{http://www.omg.org/spec/XTCE/20180204}"
SEED = int(os.environ.get("FPRIME_XTCE_TEST_SEED") or random.SystemRandom().getrandbits(32))
ROUNDS = 25

INTEGERS = [
    {"name": f"{'I' if signed else 'U'}{size}", "kind": "integer", "size": size, "signed": signed}
    for size in (8, 16, 32, 64)
    for signed in (False, True)
]
FLOATS = [{"name": f"F{size}", "kind": "float", "size": size} for size in (32, 64)]
BOOL = {"name": "bool", "kind": "bool", "size": 8}


def integer_limits(descriptor):
    """Smallest and largest value of an integer type"""
    if descriptor["signed"]:
        return -(2 ** (descriptor["size"] - 1)), 2 ** (descriptor["size"] - 1) - 1
    return 0, 2 ** descriptor["size"] - 1


def limits(descriptor):
    """First and last value of a range, and the step between values"""
    integer = descriptor["baseType"]["kind"] == "integer"
    step = 1 if integer else 1 / 8
    first, last = integer_limits(descriptor["baseType"]) if integer else (-1000.0, 1000.0)
    if "lowerBound" in descriptor:
        bound = descriptor["lowerBound"]
        first = max(first, bound["value"] + (0 if bound["inclusive"] else step))
    if "upperBound" in descriptor:
        bound = descriptor["upperBound"]
        last = min(last, bound["value"] - (0 if bound["inclusive"] else step))
    return first, last, step


class RandomDictionary:
    """Random types, with random values and their serialization

    Floats are multiples of 1/8, which F32 and F64 both hold exactly: one step past a bound is always distinct from it.
    Strings are left out, as a telemetry string is converted to a fixed size rather than to its serialized size.
    """

    def __init__(self, rng):
        self.rng = rng
        self.definitions = {}

    def define(self, kind, **fields):
        """Add a type definition, returning the descriptor that refers to it"""
        name = f"Random.{kind.capitalize()}{len(self.definitions)}"
        self.definitions[name] = {"kind": kind, "qualifiedName": name, **fields}
        return {"name": name, "kind": "qualifiedIdentifier"}

    def resolve(self, descriptor):
        """Definition or descriptor holding the content of a type"""
        while descriptor["kind"] in ("qualifiedIdentifier", "alias"):
            descriptor = (self.definitions[descriptor["name"]] if descriptor["kind"] == "qualifiedIdentifier"
                          else descriptor["underlyingType"])
        return descriptor

    def range(self):
        """Range admitting at least one value, with each bound inclusive, exclusive or absent"""
        base = self.rng.choice(INTEGERS + FLOATS)
        if base["kind"] == "integer":
            minimum, maximum = integer_limits(base)
            near = self.rng.randint(minimum, maximum)
            bounds = self.rng.sample([minimum, maximum, near, min(near + self.rng.randint(0, 3), maximum),
                                      self.rng.randint(minimum, maximum)], 2)
        else:
            bounds = [self.rng.randint(-80, 80) / 8 for _ in range(2)]
        descriptor = {"kind": "range", "baseType": base}
        for key, value in zip(("lowerBound", "upperBound"), sorted(bounds)):
            if self.rng.random() < 0.85:
                descriptor[key] = {"value": value, "inclusive": self.rng.random() < 0.5}
        first, last, _ = limits(descriptor)
        if first > last:
            return self.range()
        descriptor["name"] = f"{base['name']} in {descriptor.get('lowerBound')}, {descriptor.get('upperBound')}"
        return descriptor

    def type(self, depth=3):
        """Random type descriptor of any kind"""
        kinds = ["range", "range", "number", "bool", "enum"]
        kind = self.rng.choice(kinds + ["vector", "vector", "array", "struct", "alias"] * (depth > 0))
        if kind == "range":
            return self.range()
        if kind == "number":
            return self.rng.choice(INTEGERS + FLOATS)
        if kind == "bool":
            return BOOL
        if kind == "enum":
            values = self.rng.sample(range(100), self.rng.randint(1, 4))
            return self.define("enum", representationType=self.rng.choice(INTEGERS), default=f"C{values[0]}",
                               enumeratedConstants=[{"name": f"C{value}", "value": value} for value in values])
        if kind == "struct":
            return self.define("struct", default={}, members={
                f"m{index}": {"type": self.type(depth - 1), "index": index} for index in range(self.rng.randint(1, 4))})
        element = self.type(depth - 1)
        if kind == "vector":
            return self.vector(element)
        if kind == "array":
            return self.define("array", size=self.rng.randint(1, 3), elementType=element, default=[])
        # As written by FPP, the underlying type is never itself an alias
        definition = self.definitions.get(element["name"], {})
        underlying = definition["underlyingType"] if definition.get("kind") == "alias" else element
        return self.define("alias", type=element, underlyingType=underlying)

    def vector(self, element):
        """Vector of an element type"""
        lengths = [integer for integer in INTEGERS if not integer["signed"]]
        return self.define("vector", maxSize=self.rng.randint(1, 4), elementType=element, default=[],
                           lengthRepresentationType=self.rng.choice(lengths))

    def generate(self, descriptor, past_bounds=False, nested=False):
        """Random value of a type: the bytes F Prime serializes, the value XTCE holds, and how many are out of range"""
        content = self.resolve(descriptor)
        kind = content["kind"]
        if kind in ("struct", "array", "vector"):
            size = self.rng.randint(0, content["maxSize"]) if kind == "vector" else content.get("size")
            items = (
                [self.generate(member["type"], past_bounds, True) for member in content["members"].values()]
                if kind == "struct"
                else [self.generate(content["elementType"], past_bounds, True) for _ in range(size)]
            )
            data = b"".join(item[0] for item in items)
            values = [item[1] for item in items]
            if kind == "struct":
                values = dict(zip(content["members"], values))
            elif kind == "vector":
                data = size.to_bytes(content["lengthRepresentationType"]["size"] // 8, "big") + data
                values = {"size": size, "items": values} if nested else values
            return data, values, sum(item[2] for item in items)
        if kind == "bool":
            value = self.rng.random() < 0.5
            return (b"\xff" if value else b"\x00"), str(value), 0
        if kind == "enum":
            constant = self.rng.choice(content["enumeratedConstants"])
            return self.encode(content["representationType"], constant["value"]), constant["name"], 0
        if kind != "range":
            minimum, maximum = integer_limits(content) if kind == "integer" else (-1000, 1000)
            value = self.rng.randint(minimum, maximum) if kind == "integer" else self.rng.randint(-8000, 8000) / 8
            return self.encode(content, value), value, 0
        first, last, step = limits(content)
        choices, base = [first, last], content["baseType"]
        minimum, maximum = integer_limits(base) if base["kind"] == "integer" else (-2000.0, 2000.0)
        outside = [value for key, value in (("lowerBound", first - step), ("upperBound", last + step))
                   if key in content and minimum <= value <= maximum]
        if past_bounds and outside:
            choices = outside
        value = self.rng.choice(choices)
        return self.encode(base, value), value, int(choices is outside)

    @staticmethod
    def encode(descriptor, value):
        """Serialize a number"""
        if descriptor["kind"] == "float":
            return struct.pack(">f" if descriptor["size"] == 32 else ">d", value)
        return value.to_bytes(descriptor["size"] // 8, "big", signed=descriptor["signed"])


class XtceReader:
    """Reads packets as YAMCS does with the parts of XTCE that the converter generates for these types"""

    def __init__(self, path):
        """Index the types and parameters of the document by absolute path"""
        self.root = ET.parse(path).getroot()
        self.types, self.parameters, self.argument_types = {}, {}, {}
        self.index(self.root, "")

    def index(self, system, prefix):
        """Index one SpaceSystem and those it holds"""
        prefix = f"{prefix}/{system.get('name')}"
        for name, table in (("ParameterTypeSet", self.types), ("ParameterSet", self.parameters)):
            for item in system.findall(f"{XTCE_NS}TelemetryMetaData/{XTCE_NS}{name}/*"):
                table[f"{prefix}/{item.get('name')}"] = item
        for item in system.findall(f"{XTCE_NS}CommandMetaData/{XTCE_NS}ArgumentTypeSet/*"):
            self.argument_types[f"{prefix}/{item.get('name')}"] = item
        for child in system.findall(f"{XTCE_NS}SpaceSystem"):
            self.index(child, prefix)

    def absolute(self, reference):
        """Absolute path of a reference made from the root"""
        return reference if reference.startswith("/") else f"/{self.root.get('name')}/{reference}"

    def read(self, names, data):
        """Read parameters in order, returning their values, the number out of range, and the bytes left"""
        self.data, self.flagged, self.extracted = data, 0, {}
        for name in names:
            path = self.absolute(name)
            self.extracted[path] = self.read_type(self.absolute(self.parameters[path].get("parameterTypeRef")))
        return [self.extracted[self.absolute(name)] for name in names], self.flagged, self.data

    def read_range_argument(self, name, data):
        """Read a command argument that is a range, returning its value and whether it is out of range"""
        self.data, self.flagged = data, 0
        argument, = (item for item in self.root.iter(f"{XTCE_NS}Argument") if item.get("name") == name)
        type_ = self.argument_types[self.absolute(argument.get("argumentTypeRef"))]
        return self.read_number(type_.tag.replace(XTCE_NS, "").replace("ArgumentType", ""), type_), self.flagged

    def take(self, bits):
        """Next bytes of the packet"""
        taken, self.data = self.data[: bits // 8], self.data[bits // 8:]
        assert len(taken) == bits // 8, "Read past the end of the packet"
        return taken

    def read_type(self, path):
        """Read one value of a type"""
        type_ = self.types[path]
        kind = type_.tag.replace(XTCE_NS, "").replace("ParameterType", "")
        while type_.get("baseType") is not None:
            # Aliases take their encoding from the type they stand for, and add no content
            assert not len(type_), f"{path} changes its base type"
            type_ = self.types[self.absolute(type_.get("baseType"))]
        if kind == "Boolean":
            return str(self.take(8) != b"\x00")
        if kind == "Aggregate":
            return {member.get("name"): self.read_type(self.absolute(member.get("typeRef")))
                    for member in type_.iter(f"{XTCE_NS}Member")}
        if kind == "Array":
            ending = type_.find(f".//{XTCE_NS}EndingIndex")
            fixed = ending.find(f"{XTCE_NS}FixedValue")
            if fixed is not None:
                last = int(fixed.text)
            else:
                reference = ending.find(f".//{XTCE_NS}ParameterInstanceRef").get("parameterRef")
                size_type = self.types[self.absolute(self.parameters[self.absolute(reference)].get("parameterTypeRef"))]
                assert (size_type.get("sizeInBits"), size_type.get("signed")) != ("64", "false"), \
                    "YAMCS cannot size an array by an unsigned 64-bit value"
                adjustment = ending.find(f".//{XTCE_NS}LinearAdjustment")
                last = (self.extracted[self.absolute(reference)] * int(adjustment.get("slope"))
                        + int(adjustment.get("intercept")))
            return [self.read_type(self.absolute(type_.get("arrayTypeRef"))) for _ in range(last + 1)]
        if kind == "String":
            return self.read_nested_size(type_)
        return self.read_number(kind, type_)

    def read_nested_size(self, type_):
        """Size of a nested vector: decoded and published as org.yamcs.mdb.FprimeVectorSizeDecoder does"""
        bits = int(type_.find(f"{XTCE_NS}BinaryDataEncoding/{XTCE_NS}SizeInBits/{XTCE_NS}FixedValue").text)
        parameter, maximum = re.fullmatch(
            r"org\.yamcs\.mdb\.FprimeVectorSizeDecoder\(\{parameter: (\S+), max: (\d+)\}\)",
            type_.find(f".//{XTCE_NS}AlgorithmText").text).groups()
        size = int.from_bytes(self.take(bits), "big")
        assert size <= int(maximum), f"Size {size} is above {maximum}"
        assert parameter in self.parameters, f"{parameter} is not a parameter"
        self.extracted[parameter] = size
        return size

    def read_number(self, kind, type_):
        """Read a number or enumeration value, counting those outside the valid range of the type"""
        valid = type_.find(f"{XTCE_NS}ValidRange")
        if valid is None:
            valid = type_.find(f"{XTCE_NS}ValidRangeSet/{XTCE_NS}ValidRange")
        bounds = {} if valid is None else dict(valid.attrib)
        encoding = type_.find(f"{XTCE_NS}FloatDataEncoding")
        if encoding is not None:
            bits = int(encoding.get("sizeInBits"))
            value = struct.unpack(">f" if bits == 32 else ">d", self.take(bits))[0]
            inside = (value >= float(bounds.get("minInclusive", "-inf")) and value <= float(bounds.get("maxInclusive", "inf"))
                      and value > float(bounds.get("minExclusive", "-inf")) and value < float(bounds.get("maxExclusive", "inf")))
        else:
            encoding = type_.find(f"{XTCE_NS}IntegerDataEncoding")
            signed = encoding.get("encoding") == "twosComplement"
            value = int.from_bytes(self.take(int(encoding.get("sizeInBits"))), "big", signed=signed)
            # YAMCS compares the bounds of an unsigned type as unsigned 64-bit, and defaults to those of a signed one
            lower = int(bounds.get("minInclusive", -(2 ** 63) if signed else 0))
            upper = int(bounds.get("maxInclusive", 2 ** 63 - 1))
            if not signed:
                lower, upper = lower % 2 ** 64, upper % 2 ** 64
            inside = not bounds or lower <= value <= upper
        self.flagged += not inside
        if kind != "Enumerated":
            return value
        return {int(item.get("value")): item.get("label") for item in type_.iter(f"{XTCE_NS}Enumeration")}[value]


class TestRandomDictionaries(unittest.TestCase):
    """Test the converter with random dictionaries"""

    def convert(self, random_dictionary, channels):
        """Convert the types with a channel of each given type and a packet of all channels, returning a reader"""
        with open(Path(__file__).parent / "data" / "SimpleTestDictionary.json") as file_handle:
            contents = json.load(file_handle)
        names = [f"Random.comp.Channel{index}" for index in range(len(channels))]
        contents["typeDefinitions"] += list(random_dictionary.definitions.values())
        contents["telemetryChannels"] += [
            {"name": name, "type": type_, "id": 500 + index, "telemetryUpdate": "always"}
            for index, (name, type_) in enumerate(zip(names, channels))]
        contents["commands"].append({
            "name": "Random.comp.SET", "opcode": 700, "commandKind": "async",
            "formalParams": [{"name": f"arg{index}", "type": type_} for index, type_ in enumerate(channels)]})
        contents["telemetryPacketSets"] = [
            {"name": "Packets", "omitted": [], "members": [{"name": "Random.Packet", "id": 1, "group": 1, "members": names}]}]
        with tempfile.TemporaryDirectory() as temp_dir:
            json_path, xml_path = Path(temp_dir) / "dictionary.json", Path(temp_dir) / "dictionary.xml"
            json_path.write_text(json.dumps(contents))
            # Exits when the output does not fit the schema or refers to an undefined type
            main([str(json_path), "-o", str(xml_path)])
            return XtceReader(xml_path)

    def test_packets(self):
        """Packets are read to the values that were serialized, and exactly the values out of range are flagged"""
        for round_number in range(ROUNDS):
            rng = random.Random(f"{SEED} {round_number}")
            types = RandomDictionary(rng)
            channels = [types.range(), types.vector(types.type())] + [types.type() for _ in range(rng.randint(1, 4))]
            with self.subTest(FPRIME_XTCE_TEST_SEED=SEED, round=round_number):
                reader = self.convert(types, channels)
                container, = (item for item in reader.root.iter(f"{XTCE_NS}SequenceContainer") if item.get("name") == "Packet")
                entries = [entry.get("parameterRef") for entry in container.iter(f"{XTCE_NS}ParameterRefEntry")]
                for past_bounds in (False, False, True):
                    generated = [types.generate(type_, past_bounds) for type_ in channels]
                    values, flagged, left = reader.read(entries, b"".join(item[0] for item in generated))
                    # A vector channel is read as two parameters: its size, then its members
                    read = [value for name, value in zip(entries, values) if not name.endswith("_size")]
                    self.assertEqual(read, [item[1] for item in generated])
                    self.assertEqual(flagged, sum(item[2] for item in generated))
                    self.assertEqual(left, b"")
                    for index, (type_, (data, value, out_of_range)) in enumerate(zip(channels, generated)):
                        if types.resolve(type_)["kind"] == "range":
                            self.assertEqual(reader.read_range_argument(f"arg{index}", data), (value, out_of_range))


if __name__ == "__main__":
    unittest.main()
