# GNS3 Lab Guide (Unofficial)

Teaches Claude how to build, wire, configure and troubleshoot GNS3 network labs with the
`gns3` MCP tools: which tool calls to make for each step, the console first-access rule,
boot timing, device-specific prompts and login sequences, and how to diagnose links and
consoles.

This plugin contains one skill, `gns3-lab-automation`, and nothing that runs on its own.
It does not include the `gns3` tools the skill uses: they come from the **GNS3 Lab
(Unofficial)** plugin (`gns3-lab`) by the same author, whose README explains the setup.
That plugin already contains this skill, so use one of the two: installing both loads the
skill twice.

Install this plugin from the project's marketplace (in a terminal; the Claude desktop app reads
the same settings):

```bash
claude plugin install gns3-lab-guide --marketplace ChistokhinSV/gns3-mcp
```

## What it runs and contacts

The skill itself runs nothing and sends nothing. It tells Claude which `gns3` tool calls to
make; when the tools are missing, it tells Claude to say which plugin provides them. What
those tools contact is described in the GNS3 Lab (Unofficial) plugin's README.

GNS3 Lab Guide (Unofficial) is a community plugin. It is not made or endorsed by the GNS3
project or GNS3 Technologies; GNS3 is a trademark of its owners. Source and issues:
https://github.com/ChistokhinSV/gns3-mcp
