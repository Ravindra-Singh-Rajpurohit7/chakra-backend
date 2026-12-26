"""What copy, move and rename read from a request, checked once."""

BAD_DESTINATION = 'destination must be the id of a folder'
NO_NEW_NAME = 'new_name is required'


def read_destination(request):
    """The folder id sent as `destination`, or None if it's missing or isn't a number."""
    try:
        return int(request.data.get('destination'))
    except (TypeError, ValueError):
        return None


def read_new_name(request):
    """The name sent as `new_name`, or None if it's missing or blank."""
    new_name = request.data.get('new_name')
    return new_name if isinstance(new_name, str) and new_name.strip() else None
