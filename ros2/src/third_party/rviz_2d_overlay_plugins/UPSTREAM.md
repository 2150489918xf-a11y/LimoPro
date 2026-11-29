# Pinned RViz overlay dependency

- Upstream: <https://github.com/teamspatzenhirn/rviz_2d_overlay_plugins>
- Version: **1.2.1**
- Commit: `6d394d181c288cd44a64b84a0f82156450f15eab`
- License: BSD-3-Clause; retained in `LICENSE` and package source files.
- Included: the two ROS packages, their source, message definitions, notices and READMEs.
- Omitted: upstream CI and documentation-generation assets, images and Doxyfile.

This source is included so that another Foxy robot can build the same plugin
without depending on a moving upstream branch or an unavailable binary package.
It remains a third-party display plugin; LIMO-specific telemetry belongs in
`limo_telemetry`, not here. Compatibility changes, if needed, are listed below.

## Local compatibility changes

- `src/pie_chart_display.cpp`: explicitly include `<iomanip>` for
  `std::setprecision`; GCC 9 / Foxy does not supply it through the other headers.
  No plugin behavior or message schema changes.
- Remove trailing whitespace in `pie_chart_display.cpp` and its header.
- `OverlayTextDisplay`: add `Main View Only` (default true). A main-render-window
  viewport listener shows the HUD only while that viewport renders, then hides it
  before Camera panels render. This avoids duplicating the large telemetry HUD
  over small camera images; Ogre overlays do not honor RViz display visibility
  masks. Set the property false to restore the upstream multi-view behavior.
