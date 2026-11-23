package org.apache.guacamole.remoteops;

import java.time.Instant;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/** Typed internal messages. No guacd connection ID crosses this boundary. */
final class CollaborationWire {

    private CollaborationWire() {
    }

    static final class Authorization {
        final boolean ownerValid;
        final boolean guestValid;
        final int ownerMaxAgeMillis;
        final int guestMaxAgeMillis;

        Authorization(boolean ownerValid, boolean guestValid, int ownerMaxAgeMillis,
                int guestMaxAgeMillis) {
            if (ownerMaxAgeMillis < 0 || ownerMaxAgeMillis > 10000
                    || guestMaxAgeMillis < 0 || guestMaxAgeMillis > 10000)
                throw new IllegalArgumentException("Invalid collaboration authorization age");
            this.ownerValid = ownerValid;
            this.guestValid = guestValid;
            this.ownerMaxAgeMillis = ownerMaxAgeMillis;
            this.guestMaxAgeMillis = guestMaxAgeMillis;
        }

        static Authorization parse(Map<String, String> fields) {
            return new Authorization(flag(fields, "owner_valid"), flag(fields, "guest_valid"),
                    Integer.parseInt(fields.get("owner_max_age_ms")),
                    Integer.parseInt(fields.get("guest_max_age_ms")));
        }
    }

    static final class Command {
        final UUID collaborationId;
        final UUID commandId;
        final UUID originalTunnelId;
        final UUID anchorId;
        final long epoch;
        final String kind;
        final UUID stopGeneration;
        final Authorization authorization;
        final List<UUID> closeTransports;

        Command(UUID collaborationId, UUID commandId, UUID originalTunnelId, UUID anchorId,
                long epoch, String kind, UUID stopGeneration, Authorization authorization,
                List<UUID> closeTransports) {
            this.collaborationId = collaborationId;
            this.commandId = commandId;
            this.originalTunnelId = originalTunnelId;
            this.anchorId = anchorId;
            this.epoch = epoch;
            this.kind = kind;
            this.stopGeneration = stopGeneration;
            this.authorization = authorization;
            this.closeTransports = Collections.unmodifiableList(new ArrayList<>(closeTransports));
        }

        static Command parse(Map<String, String> fields) {
            String kind = fields.get("kind");
            if (!("prepare".equals(kind) || "control".equals(kind) || "leave".equals(kind)
                    || "stop".equals(kind) || "none".equals(kind) || "finished".equals(kind)))
                throw new IllegalArgumentException("Unknown collaboration command");
            List<UUID> targets = new ArrayList<>();
            String closeIds = fields.get("close_transport_ids");
            if (closeIds != null && !closeIds.isEmpty()) {
                for (String id : closeIds.split(",", -1))
                    targets.add(UUID.fromString(id));
            }
            return new Command(uuid(fields, "collaboration_id"), uuid(fields, "command_id"),
                    uuid(fields, "original_tunnel_id"), uuid(fields, "anchor_id"),
                    Long.parseLong(fields.get("epoch")), kind, uuid(fields, "stop_generation"),
                    Authorization.parse(fields), targets);
        }
    }

    static final class Grant {
        final UUID collaborationId;
        final UUID runtimeId;
        final long epoch;
        final UUID reservationId;
        final boolean guest;
        final boolean writable;
        final boolean inputAllowed;
        final UUID originalTunnelId;
        final Instant expiresAt;
        final UUID leaseId;

        Grant(UUID collaborationId, UUID runtimeId, long epoch, UUID reservationId,
                boolean guest, boolean writable, boolean inputAllowed, UUID originalTunnelId,
                Instant expiresAt, UUID leaseId) {
            this.collaborationId = collaborationId;
            this.runtimeId = runtimeId;
            this.epoch = epoch;
            this.reservationId = reservationId;
            this.guest = guest;
            this.writable = writable;
            this.inputAllowed = inputAllowed;
            this.originalTunnelId = originalTunnelId;
            this.expiresAt = expiresAt;
            this.leaseId = leaseId;
        }

        static Grant parse(Map<String, String> fields) {
            String actor = fields.get("actor");
            if (!("owner".equals(actor) || "guest".equals(actor)))
                throw new IllegalArgumentException("Unknown collaboration participant");
            boolean writable = flag(fields, "writable");
            boolean inputAllowed = fields.containsKey("input_allowed")
                    ? flag(fields, "input_allowed") : writable;
            return new Grant(requiredUuid(fields, "collaboration_id"),
                    requiredUuid(fields, "runtime_id"), Long.parseLong(fields.get("epoch")),
                    requiredUuid(fields, "reservation_id"), "guest".equals(actor),
                    writable, inputAllowed, requiredUuid(fields, "original_tunnel_id"),
                    Instant.parse(fields.get("expires_at")), requiredUuid(fields, "lease_id"));
        }
    }

    static final class Receipt {
        final UUID collaborationId;
        final UUID runtimeId;
        final UUID commandId;
        final long epoch;
        final String kind;
        final UUID transportId;
        final UUID stopGeneration;

        Receipt(UUID collaborationId, UUID runtimeId, UUID commandId, long epoch,
                String kind, UUID transportId, UUID stopGeneration) {
            this.collaborationId = collaborationId;
            this.runtimeId = runtimeId;
            this.commandId = commandId;
            this.epoch = epoch;
            this.kind = kind;
            this.transportId = transportId;
            this.stopGeneration = stopGeneration;
        }
    }

    private static UUID requiredUuid(Map<String, String> fields, String key) {
        UUID value = uuid(fields, key);
        if (value == null)
            throw new IllegalArgumentException("Missing collaboration binding");
        return value;
    }

    private static UUID uuid(Map<String, String> fields, String key) {
        String value = fields.get(key);
        return value == null ? null : UUID.fromString(value);
    }

    private static boolean flag(Map<String, String> fields, String key) {
        String value = fields.get(key);
        if (!("true".equals(value) || "false".equals(value)))
            throw new IllegalArgumentException("Invalid collaboration flag");
        return "true".equals(value);
    }
}
