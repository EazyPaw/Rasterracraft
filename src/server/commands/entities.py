from src.server.attributes import AttributeModifier, AttributeOperation
from src.server import damange_type
from src.server.entity_registry import create_entity, get_entity_type
from src.server.text import Text

from src.server.player import Player
from src.server.status_effects import (
    INFINITE_DURATION, STATUS_EFFECTS, StatusEffectInstance, get_status_effect,
)

from .components import parse_compound
from .coordinates import number, resolve_position
from .lexer import unquote
from .registry import register_command
from .source import look_elevation, look_towards, rotation


class EntityCommands:
    @staticmethod
    def _parse_effect_boolean(value: str) -> bool:
        value = str(value).strip().lower()
        if value == "true":
            return True
        if value == "false":
            return False
        raise ValueError("hideParticles must be true or false")

    @register_command("effect", "give <target> <effect> infinite? <integer>? true|false?",
                      "give <target> <effect> <integer>? <integer>? true|false?",
                      "clear <target>? <effect>?", operator=True)
    def effect_command(self, args, executor: Player | str):
        """Execute Java-style ``/effect give`` and ``/effect clear``."""
        if not args or args[0] not in {"give", "clear"}:
            raise ValueError(
                "Usage: /effect give <targets> <effect> [seconds|infinite] "
                "[amplifier] [hideParticles] | /effect clear [targets] [effect]"
            )

        action = args[0]
        if action == "clear":
            if len(args) > 3:
                raise ValueError("Usage: /effect clear [targets] [effect]")
            target_token = args[1] if len(args) >= 2 else "@s"
            targets = self.target_selector(target_token, executor)
            if not targets:
                raise ValueError(f"No targets matched: {target_token}")
            effect = None
            if len(args) == 3:
                effect = get_status_effect(args[2])
                if effect is None:
                    raise ValueError(f"Unknown effect: {args[2]}")
            changed = 0
            for target in targets:
                if effect is None:
                    changed += target.clear_status_effects()
                elif target.remove_status_effect(effect.id):
                    changed += 1
            if changed == 0:
                raise ValueError("No effects were cleared")
            return f"Cleared {changed} effect(s) from {len(targets)} target(s)"

        if not 3 <= len(args) <= 6:
            raise ValueError(
                "Usage: /effect give <targets> <effect> [seconds|infinite] "
                "[amplifier] [hideParticles]"
            )
        target_token = args[1]
        targets = self.target_selector(target_token, executor)
        if not targets:
            raise ValueError(f"No targets matched: {target_token}")
        effect = get_status_effect(args[2])
        if effect is None:
            available = ", ".join(STATUS_EFFECTS)
            raise ValueError(f"Unknown effect: {args[2]}. Available: {available}")

        seconds_token = args[3].lower() if len(args) >= 4 else "30"
        if seconds_token == "infinite":
            duration = INFINITE_DURATION
        else:
            try:
                seconds = int(seconds_token)
            except ValueError as exc:
                raise ValueError(f"Invalid duration: {seconds_token}") from exc
            if not 1 <= seconds <= 1_000_000:
                raise ValueError("Duration must be between 1 and 1000000 seconds")
            duration = seconds * 20

        try:
            amplifier = int(args[4]) if len(args) >= 5 else 0
        except ValueError as exc:
            raise ValueError(f"Invalid amplifier: {args[4]}") from exc
        if not 0 <= amplifier <= 255:
            raise ValueError("Amplifier must be between 0 and 255")
        hide_particles = (
            self._parse_effect_boolean(args[5]) if len(args) >= 6 else False
        )
        instance = StatusEffectInstance(
            effect.id,
            duration,
            amplifier,
            ambient=False,
            show_particles=not hide_particles,
            show_icon=not hide_particles,
        )
        changed = sum(target.add_status_effect(instance) for target in targets)
        if changed == 0:
            raise ValueError("Could not apply the requested effect")
        duration_text = (
            "infinite" if duration == INFINITE_DURATION else f"{duration // 20}s"
        )
        return (
            f"Applied {effect.id} {amplifier + 1} to {changed} target(s) "
            f"for {duration_text}"
        )

    @register_command("summon", "<entity> <pos> <nbt>?", "<entity> <pos2> <nbt>?",
                      "<entity> <nbt>?", operator=True)
    def summon_command(self, args, executor):
        source = self.source(executor).anchored()
        entity_id, *rest = self.command_arguments("summon", args)
        if get_entity_type(entity_id, summonable_only=True) is None:
            raise ValueError(f"Unknown or non-summonable entity: {entity_id}")
        coords = rest.pop(0) if rest and isinstance(rest[0], tuple) else ("~", "~")
        x, y, z = resolve_position(coords, source, layered=True)
        if not 0 <= y < source.world.attribute.MAX_BUILD_HEIGHT:
            raise ValueError("Entity position is outside the world height")
        nbt = parse_compound(rest[0]) if rest else {}
        entity = create_entity(entity_id, x, y, source.world, z)
        entity.apply_summon_nbt(nbt)
        source.world.spawn_entity(entity)
        return f"Summoned {entity_id} at ({entity.x:g}, {entity.y:g}, {entity.z})"

    @register_command("teleport",
                      *(f"{target}{position}{rotation}" for target in ("", "<target> ") for position in ("<pos>", "<pos2>")
                        for rotation in (" facing <pos>", " facing <pos2>", " facing entity <target> eyes|feet?",
                                         " <rotation> <rotation>", "")),
                      "<target> <target>", "<target>", aliases=("tp",), operator=True)
    def teleport(self, args, executor):
        origin = self.source(executor)
        source = origin.anchored()
        first, *rest = self.command_arguments("teleport", args)
        targets = self.require_targets("@s", executor) if isinstance(first, tuple) or not rest else self.require_targets(first, executor)
        destination = first if isinstance(first, tuple) or not rest else rest.pop(0)
        look = None
        angles = None
        layer = None
        if isinstance(destination, tuple):
            x, y, _ = resolve_position(destination, source)
            world = source.world
            if rest and rest[0] == "facing":
                if rest[1] == "entity":
                    face = self.require_targets(rest[2], executor, single=True)[0]
                    h = getattr(face, "eye_height", 0) if len(rest) == 4 and rest[3] == "eyes" else 0
                    look = face.x, face.y + h
                else:
                    look = resolve_position(rest[1], source)[:2]
            elif rest:
                angles = rest
        else:
            entity = self.require_targets(destination, executor, single=True)[0]
            x, y, layer, world = entity.x, entity.y, getattr(entity, "z", 0), entity.world
            angles = ("-90" if entity.facing == 1 else "90", str(-look_elevation(entity)))
        for entity in targets:
            changed_look = look is not None or angles is not None
            if look is not None:
                facing, elevation = look_towards(look[0] - x, look[1] - y, entity.facing, look_elevation(entity))
            elif angles is not None:
                facing, elevation = rotation(*angles, entity.facing, look_elevation(entity))
            if changed_look:
                self._apply_look(entity, facing, elevation)
            different_world = entity.world is not world
            transfer = different_world and not isinstance(entity, Player)
            if transfer:
                entity.world.remove_entity(entity)
                entity._tracking_players = set()
            if layer is not None or different_world:
                entity.z = layer if layer is not None else 0
            entity.teleport_to(x, y, world)
            if transfer:
                world.spawn_entity(entity)
            if not isinstance(entity, Player):
                entity.teleport_revision = getattr(entity, "teleport_revision", 0) + 1
            elif changed_look:
                entity.send_look()
        return f"Teleported {len(targets)} entit{'y' if len(targets) == 1 else 'ies'} to ({x:g}, {y:g})"

    @register_command("kill", "<target>?", operator=True)
    def kill_command(self, args, executor):
        targets = self.require_targets(args[0] if args else "@s", executor)
        killed = 0
        for entity in targets:
            if entity.health <= 0 or entity.removed:
                continue
            health = entity.health
            entity.health = entity.absorption_amount = 0
            entity.last_damage_type = damange_type.GENERIC
            entity.last_damage_source = None
            if isinstance(entity, Player):
                entity.on_damage_applied(health, health, damange_type.GENERIC, None)
            else:
                entity.die()
            killed += 1
        if not killed:
            raise ValueError("No living targets")
        return f"Killed {killed} target(s)"

    @register_command("damage", "<target> <number> <damage>?", "<target> <number> <damage> at <pos>",
                      "<target> <number> <damage> at <pos2>",
                      "<target> <number> <damage> by <target>",
                      "<target> <number> <damage> by <target> from <target>", operator=True)
    def damage_command(self, args, executor):
        target, amount, *rest = self.command_arguments("damage", args)
        value = number(amount)
        if value < 0:
            raise ValueError("Damage cannot be negative")
        entity = self.require_targets(target, executor, single=True)[0]
        types = {entry.__name__.lower(): entry for entry in damange_type.DamageType.__subclasses__()}
        kind = types.get(rest[0].removeprefix("minecraft:") if rest else "generic")
        if kind is None:
            raise ValueError(f"Unknown damage type: {rest[0]}")
        attacker = None
        if len(rest) > 1:
            if rest[1] == "by":
                attacker = self.require_targets(rest[-1], executor, single=True)[0]
                if len(rest) > 3:
                    self.require_targets(rest[2], executor, single=True)
            else:
                resolve_position(rest[2], self.source(executor).anchored())
        applied = entity.apply_damage(value, kind, source=attacker, allow_zero_damage=True)
        if not applied and value:
            raise ValueError("Target did not take damage")
        return f"Applied {applied:g} damage"

    @register_command("attribute", "<target> <attribute> get <number>?",
                      "<target> <attribute> base get <number>?", "<target> <attribute> base set <number>",
                      "<target> <attribute> modifier add <word> <number> add_value|add_multiplied_base|add_multiplied_total",
                      "<target> <attribute> modifier remove <word>",
                      "<target> <attribute> modifier value get <word> <number>?", operator=True)
    def attribute_command(self, args, executor):
        target, attribute, action, *rest = args
        entity = self.require_targets(target, executor, single=True)[0]
        instance = entity.get_attribute_instance(attribute)
        if action == "get":
            value = instance.value * (number(rest[0]) if rest else 1)
        elif action == "base" and rest[0] == "get":
            value = instance.base_value * (number(rest[1]) if len(rest) > 1 else 1)
        elif action == "base":
            instance.base_value = number(rest[1])
            value = instance.base_value
        elif rest[0] == "add":
            _, name, amount, operation = rest
            if instance.get_modifier(name) is not None:
                raise ValueError(f"Modifier already exists: {name}")
            entity.add_attribute_modifier(attribute, AttributeModifier(name, number(amount), AttributeOperation.parse(operation)),
                                          permanent=True)
            value = instance.value
        elif rest[0] == "remove":
            if not entity.remove_attribute_modifier(attribute, rest[1]):
                raise ValueError(f"Unknown modifier: {rest[1]}")
            value = instance.value
        else:
            modifier = instance.get_modifier(rest[2])
            if modifier is None:
                raise ValueError(f"Unknown modifier: {rest[2]}")
            value = modifier.amount * (number(rest[3]) if len(rest) > 3 else 1)
        return f"{attribute} = {value:g}"

    @register_command("tag", "<target> list", "<target> add|remove <word>", operator=True)
    def tag_command(self, args, executor):
        targets = self.require_targets(args[0], executor)
        if args[1] == "list":
            tags = sorted(set().union(*(entity.command_tags for entity in targets)))
            return Text("Tags: " + (", ".join(tags) if tags else "(none)"))
        value = unquote(args[2])
        if not 1 <= len(value) <= 128:
            raise ValueError("Invalid tag length")
        changed = 0
        for entity in targets:
            if args[1] == "add" and value not in entity.command_tags and len(entity.command_tags) < 1024:
                entity.command_tags.add(value)
                changed += 1
            elif args[1] == "remove" and value in entity.command_tags:
                entity.command_tags.remove(value)
                changed += 1
        if not changed:
            raise ValueError("No tags changed")
        return f"Updated tags on {changed} target(s)"

    @register_command("rotate", "<target> <rotation> <rotation>", "<target> facing <pos>",
                      "<target> facing <pos2>", "<target> facing entity <target> feet|eyes?", operator=True)
    def rotate_command(self, args, executor):
        target, *rotation_args = self.command_arguments("rotate", args)
        entity = self.require_targets(target, executor, single=True)[0]
        if rotation_args[0] == "facing":
            if rotation_args[1] == "entity":
                other = self.require_targets(rotation_args[2], executor, single=True)[0]
                x, y = other.x, other.y
                if len(rotation_args) == 4 and rotation_args[3] == "eyes":
                    y += getattr(other, "eye_height", 0)
            else:
                x, y, _ = resolve_position(rotation_args[1], self.source(executor).anchored())
            facing, elevation = look_towards(x - entity.x, y - entity.y, entity.facing, look_elevation(entity))
        else:
            facing, elevation = rotation(*rotation_args, entity.facing, look_elevation(entity))
        self._apply_look(entity, facing, elevation)
        if isinstance(entity, Player):
            entity.send_look()
        return "Rotated target"

    @staticmethod
    def _apply_look(entity, facing, elevation):
        entity.facing = facing
        entity.look_angle = elevation * (1 if facing == 1 else -1)
