# Task 1 — FreeCAD Natural Language & MCP Integration

@../_brief/COMMON.md

## Objective
Build a working integration that lets a user interact with FreeCAD through natural language using MCP. The user describes what they want to design; the system interprets the request and performs the corresponding actions inside FreeCAD.

## Expected functionality
- Connect an AI assistant to FreeCAD through MCP.
- Understand natural language design instructions.
- Create actual 3D designs inside FreeCAD.
- Modify previously generated designs through additional instructions.
- Retrieve information about the currently open design.
- Understand and preserve relevant design requirements when modifications are requested.
- Identify unsuccessful operations and communicate errors.
- Save and export generated designs.
- Allow users to interact with FreeCAD manually and continue working with the AI afterward.

## Example requests
- "Create a rectangular plate measuring 100 × 60 × 5 mm with four mounting holes."
- "Round the corners of the plate."
- "Increase its thickness to 8 mm."
- "Move the mounting holes closer to the center."
- "Create a cylindrical object with a hollow center."
- "Tell me the dimensions of the currently selected object."
- "Export the completed design."

## Research requirements
- Research existing FreeCAD integrations, available MCP servers, plugins, extensions and other ways of interacting with the software.
- Existing solutions may be used, modified or extended. **Simply installing an existing integration and demoing its default functionality is not sufficient.**
- Demonstrate own contribution: improvements, extra functionality, reliability, usability or integration capabilities.

## UI/UX expectations
- Clean, intuitive interface for talking to the AI, understanding the actions performed and inspecting results inside FreeCAD.
- Meaningful feedback when operations succeed, fail or need more information.

## Required demonstration
- Create at least **two different designs** through natural language.
- Modify an existing design.
- Retrieve design information.
- Export the final result.

## Cross-task notes
- The MCP server built here can be reused as one of the three servers in Task 3 (`../03-multi-app-mcp`).
- Task 2 has an example "Open FreeCAD and tell me which project is currently open" — a FreeCAD query API here helps there too.
