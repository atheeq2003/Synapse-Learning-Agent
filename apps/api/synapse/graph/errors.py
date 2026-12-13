"""Errors of the topic flow. Fixed words only: never the topic, a name or a model answer."""

from synapse.errors import DomainError


class TopicRefusedError(DomainError):
    """The topic is outside the content policy. Nothing about it was stored."""

    code = "topic_refused"
    detail = "Synapse can't build a map for that topic. Try a different one."


class TopicUnavailableError(DomainError):
    """The policy check or the naming step could not run, so the topic was not resolved."""

    code = "topic_unavailable"
    detail = "Topics can't be resolved right now. Try again in a moment."


class TopicAlreadyResolvedError(DomainError):
    code = "topic_already_resolved"
    detail = "This topic already has a meaning."


class InvalidSenseError(DomainError):
    code = "invalid_sense"
    detail = "That is not one of the meanings offered."


class MapBuildBusyError(DomainError):
    """Another request started this map's build at the same moment and it ended before this one
    could attach. Asking again starts a new build."""

    code = "map_build_busy"
    detail = "The map could not be started. Try again in a moment."


class TopicNotResolvedError(DomainError):
    """The topic is still waiting for the learner to pick a meaning, so it has no map."""

    code = "topic_not_resolved"
    detail = "Pick a meaning for this topic first."


class InvalidCalibrationError(DomainError):
    code = "invalid_calibration"
    detail = "Those are not valid calibration answers."


class MapNotReadyError(DomainError):
    """The topic's base map is not stored yet, so there is nothing to extend."""

    code = "map_not_ready"
    detail = "The map is still being built. Try again when it is ready."


class InvalidExtensionDepthError(DomainError):
    code = "invalid_extension_depth"
    detail = "That many levels is more than this instance allows."
