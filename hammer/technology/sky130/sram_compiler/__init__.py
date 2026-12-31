import json
import os
import re
from pathlib import Path

from hammer.technology.sky130 import _write_cache_file
from hammer.vlsi import (
    MMMCCorner,
    MMMCCornerType,
    HammerTool,
    HammerToolStep,
    HammerSRAMGeneratorTool,
    SRAMParameters,
)
from hammer.tech import Corner, Supplies, Provide
from hammer.vlsi.units import VoltageValue, TemperatureValue
from hammer.tech import Library, ExtraLibrary
from typing import NamedTuple, Dict, Any, List, Optional, Set, Tuple
from abc import ABCMeta, abstractmethod


SKY130_DIR = Path(__file__).parents[1]
SRAM_FAMILIES = ("sram22", "sky130_sram_")
# The Sram22 macros with the pins ce and rstb, and those without them
SRAM22_LISTS = ("sram-cache.json", "extra/sram22/sram-cache.json")


class SKY130SRAMGenerator(HammerSRAMGeneratorTool):
    def tool_config_prefix(self) -> str:
        return "sram_generator.sky130"

    def version_number(self, version: str) -> int:
        return 0

    def generate_all_srams_and_corners(self) -> bool:
        self.take_list_of_installed_macros()
        srams = []
        for params in self.input_parameters:
            if not params.name.startswith(SRAM_FAMILIES):
                srams.append(params)  # generate_sram reports it, unless a class that extends this one has it
                continue
            sram_dir = os.path.join(self.macros_dir(params.name), params.name)
            if os.path.isdir(sram_dir):
                srams.append(params)
            else:
                self.logger.warning(f"SRAM {params.name} is left out, there is no folder {sram_dir}")
        self.input_parameters = srams
        self.check_pins([params.name for params in srams if params.name.startswith(SRAM_FAMILIES)])
        return super().generate_all_srams_and_corners()

    def take_list_of_installed_macros(self) -> None:
        """ Load the macros of the other list in SRAM22_LISTS when the project has the whole list of one version of the
        macros and the folder has the other version. A list that the project made itself stays as it is. """
        given = self.get_setting("vlsi.inputs.sram_parameters") or []
        lists = [json.loads((SKY130_DIR / name).read_text()) for name in SRAM22_LISTS]
        for name, srams, other in zip(reversed(SRAM22_LISTS), lists, reversed(lists)):
            if all(sram in given for sram in srams) and self.differing_pins(srams) and not self.differing_pins(other):
                self.logger.info(f"Loading the macros of {SKY130_DIR / name}, which fits the installed ones")
                names = {sram["name"] for sram in other}
                kept = [sram for sram in given if sram["name"] not in names and (
                    sram not in srams or os.path.isdir(os.path.join(self.macros_dir(sram["name"]), sram["name"])))]
                self.input_parameters = [SRAMParameters.from_setting(sram) for sram in kept + other]
                return

    def differing_pins(self, srams: List[Dict[str, Any]]) -> Set[str]:
        """ Return the pins that only the given descriptions or only the installed macros have. """
        differing: Set[str] = set()
        for sram in srams:
            model = Path(self.macros_dir(sram["name"])) / sram["name"] / f"{sram['name']}.v"
            if sram.get("ports") and model.is_file():
                listed = {name for port in sram["ports"] for key, name in port.items() if key.endswith("port name")}
                listed |= {port["name"] for port in sram.get("extra ports", [])}
                words = set(re.findall(r"\w+", model.read_text(errors="replace")))
                differing |= (listed - words) | ({"ce", "rstb"} & words - listed)
        return differing

    def check_pins(self, sram_names: List[str]) -> None:
        """ Warn when the list that the project takes its SRAMs from describes another version of the macros. """
        differing = self.differing_pins([sram for sram in self.get_setting("vlsi.inputs.sram_parameters")
                                         if sram["name"] in sram_names])
        if differing:
            self.logger.warning(f"The SRAM macros and the list in vlsi.inputs.sram_parameters differ in the pins "
                                f"{', '.join(sorted(differing))}. For a design that was made from this list "
                                f"(SMEMS_CACHE in Chipyard), take sram-cache.json in {SKY130_DIR} for macros with "
                                f"ce and rstb and extra/sram22/sram-cache.json for macros without them.")

    def macros_dir(self, sram_name: str) -> str:
        """ Return the folder with the macros of the family that the SRAM belongs to. """
        if sram_name.startswith("sram22"):
            key = "technology.sky130.sram22_sky130_macros"
        elif sram_name.startswith("sky130_sram_"):
            key = "technology.sky130.openram_lib"
        else:
            raise ValueError(f"SRAM {sram_name} is not supported: its name must start with sram22 or sky130_sram_")
        macros_dir = self.get_setting(key)
        if not macros_dir:
            raise ValueError(f"SRAM {sram_name} needs the folder of its macros: set {key}")
        return macros_dir

    # Run generator for a single sram and corner
    def generate_sram(self, params: SRAMParameters, corner: MMMCCorner) -> ExtraLibrary:
        cache_dir = os.path.abspath(self.technology.cache_dir)
        speed_name: Optional[str] = None
        # TODO: this is really an abuse of the corner stuff
        if corner.type == MMMCCornerType.Setup:
            speed_name = "slow"
            speed = "SS"
            # self.logger.error("SKY130 SRAM cache does not support corner: {}".format(speed_name))
        elif corner.type == MMMCCornerType.Hold:
            speed_name = "fast"
            speed = "FF"
            # self.logger.error("SKY130 SRAM cache does not support corner: {}".format(speed_name))
        elif corner.type == MMMCCornerType.Extra:
            speed_name = "typical"
            speed = "TT"

        if params.family != "1rw" and params.family != "1rw1r":
            self.logger.error(
                "SKY130 SRAM cache does not support family:{f}".format(f=params.family)
            )
            return ExtraLibrary(prefix=None, library=None)  # type: ignore

        base_dir = self.macros_dir(params.name)
        # SRAM22 SRAMs
        if params.name.startswith("sram22"):
            self.logger.info(f"Compiling {params.family} memories to SRAM22 instances")
            # s=round(round(params.width*params.depth/8, -3)/1000) # size in kiB
            w = params.width
            d = params.depth
            sram_name = params.name
            # TODO: replace this if SRAM22 characterization done for other corners
            # we only have typical lib for sky130 srams
            temp = corner.temp.value_in_units("C")
            corner_str = "{speed}_{temp}C_{volt}".format(
                speed=speed.lower(),
                volt="{:.2f}".format(corner.voltage.value_in_units("V")).replace(
                    ".", "v"
                ),
                temp=(
                    "{:03g}".format(temp).replace(".", "p")
                    if temp > 0
                    else "n{:02g}".format(-temp).replace(".", "p")
                ),
            )

            lib_paths = ["{b}/{n}/{n}_{c}{f}.lib".format(b=base_dir, n=sram_name, c=c, f=fidelity)
                         for c in [corner_str, "tt_025C_1v80"] for fidelity in [".rcc", ".rc", ".c", ""]]
            lib_path = next(filter(os.path.exists, lib_paths), None)
            if lib_path is None:
                lib_path = lib_paths[3]
                self.logger.error(f"SRAM {sram_name} has no library for corner {corner_str}")
            elif lib_path not in lib_paths[:4]:
                self.logger.warning(f"SRAM {sram_name} has no library for corner {corner_str}, "
                                    f"using {os.path.basename(lib_path)}")

            lef_file = "{b}/{n}/{n}.lef".format(b=base_dir, n=sram_name)
            if not os.path.exists(lef_file):
                self.logger.error(f"No LEF for: {sram_name} ({lef_file})")

            # Newer checkouts have the layouts only as .gds.gz
            gds_file = "{b}/{n}/{n}.gds".format(b=base_dir, n=sram_name)
            if not os.path.exists(gds_file) and os.path.exists(gds_file + ".gz"):
                gds_file += ".gz"

            # sram22.spice has the netlists of all macros. The technology loads it, but not with another .tech.json.
            spice_file: Optional[str] = "{b}/{n}/{n}.spice".format(b=base_dir, n=sram_name)
            merged_spice = os.path.join(base_dir, "sram22.spice")
            if os.path.isfile(merged_spice):
                spice_file = merged_spice if getattr(self.technology, "has_own_config", False) else None

            return ExtraLibrary(
                prefix=None,
                library=Library(
                    name=sram_name,
                    nldm_liberty_file=lib_path,
                    lef_file="{b}/{n}/{n}.lef".format(b=base_dir, n=sram_name),
                    gds_file=gds_file,
                    spice_file=spice_file,
                    verilog_sim="{b}/{n}/{n}.v".format(b=base_dir, n=sram_name),
                    corner=Corner(
                        nmos=speed_name,
                        pmos=speed_name,
                        temperature=str(corner.temp.value_in_units("C")) + " C",
                    ),
                    supplies=Supplies(
                        VDD=str(corner.voltage.value_in_units("V")) + " V", GND="0 V"
                    ),
                    provides=[Provide(lib_type="sram", vt=params.vt)],
                ),
            )

        # OpenRAM SRAMs
        else:
            self.logger.info(f"Compiling {params.family} memories to OpenRAM instances")
            sram_name = params.name
            lib_path = "{b}/{n}/{n}_TT_1p8V_25C.lib".format(b=base_dir, n=sram_name)
            if not os.path.exists(lib_path):
                self.logger.error(f"SRAM {sram_name} has no library {lib_path}")
            elif speed_name != "typical":
                self.logger.warning(f"SRAM {sram_name} has no library for corner {corner.name}, "
                                    f"using {os.path.basename(lib_path)}")

            self.setup_openram_spice(sram_name)
            self.setup_openram_lef(sram_name)
            self.setup_openram_verilog(sram_name)

            return ExtraLibrary(
                prefix=None,
                library=Library(
                    name=sram_name,
                    nldm_liberty_file=lib_path,
                    lef_file="{b}/{n}/{n}.lef".format(b=cache_dir, n=sram_name),
                    gds_file="{b}/{n}/{n}.gds".format(b=base_dir, n=sram_name),
                    spice_file="{b}/{n}/{n}.lvs.sp".format(b=cache_dir, n=sram_name),
                    verilog_sim="{b}/{n}/{n}.v".format(b=cache_dir, n=sram_name),
                    corner=Corner(
                        nmos=speed_name,
                        pmos=speed_name,
                        temperature=str(corner.temp.value_in_units("C")) + " C",
                    ),
                    supplies=Supplies(
                        VDD=str(corner.voltage.value_in_units("V")) + " V", GND="0 V"
                    ),
                    provides=[Provide(lib_type="sram", vt=params.vt)],
                ),
            )

    def openram_file(self, sram_name: str, suffix: str) -> Tuple[str, Path]:
        """ Return the text of a file of an OpenRAM macro and the path of its modified copy in the tech cache. """
        name = f"{sram_name}/{sram_name}{suffix}"
        source_path = Path(self.macros_dir(sram_name)) / name
        if not source_path.exists():
            raise FileNotFoundError(f"SRAM file not found: {source_path}")
        dest_path = Path(self.technology.cache_dir) / name
        self.logger.info(f"Modifying SRAM file: {source_path} -> {dest_path}")
        return source_path.read_text(), dest_path

    def setup_openram_spice(self, sram_name: str) -> None:
        """ Give the devices the names that the LVS decks use. """
        text, dest_path = self.openram_file(sram_name, ".lvs.sp")
        text = text.replace("sky130_fd_pr__pfet_01v8", "pshort").replace("sky130_fd_pr__nfet_01v8", "nshort")
        if sram_name == "sky130_sram_1kbyte_1rw1r_8x1024_8":
            text = text.replace("wmask0[0]", "wmask0")
        _write_cache_file(dest_path, text)

    def setup_openram_lef(self, sram_name: str) -> None:
        """ Remove the UNITS block. """
        text, dest_path = self.openram_file(sram_name, ".lef")
        _write_cache_file(dest_path, re.sub(r"^[ \t]*UNITS.*?^[ \t]*END UNITS[^\n]*\n", "", text, flags=re.M | re.S))

    def setup_openram_verilog(self, sram_name: str) -> None:
        """ Move 'mem' declaration before it is referenced in the verilog. """
        text, dest_path = self.openram_file(sram_name, ".v")
        lines = text.splitlines(keepends=True)
        insert_idx = 0
        for i, line in enumerate(lines):
            if insert_idx == 0 and line.strip().startswith("always"):
                insert_idx = i
            elif insert_idx > 0 and line.strip() == "reg [DATA_WIDTH-1:0]    mem [0:RAM_DEPTH-1];":
                lines.insert(insert_idx, lines.pop(i))
        _write_cache_file(dest_path, "".join(lines))


tool = SKY130SRAMGenerator