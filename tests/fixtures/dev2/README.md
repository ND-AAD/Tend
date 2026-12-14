# Tend project archives from Attedra 0.3.0.dev2

Three synthetic exports from the previous Tend pin, made before the upgrade.
Each has owner person:nick@example.com and project launch. Each records the
owner directing sync at 2026-11-05T10:00:00Z before the artwork was reissued.
The original Tend export digests are stored in receipts.json.

- launch uses examples/launch.json unchanged.
- carry adds a second rule with the same carry value on the sync option,
  item rule2, source register, context rev-4.
- handover begins with both artwork and deck at v2, then proposes v3 for
  artwork. The old reader left two open periods for the same conflict.

Use these files as immutable test inputs. A real restoration needs the
original owner’s digest kept separately from the archive.
