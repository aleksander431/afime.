def editable_batch(request, page):
    """Page from the number of cards still displayed after inline edits."""
    offset = request.headers.get("X-Afime-List-Offset", "")
    if not (1 <= len(offset) <= 9 and offset.isascii() and offset.isdecimal()):
        return page.object_list, page.has_next()
    start = int(offset)
    size = page.paginator.per_page
    batch = list(page.paginator.object_list[start:start + size + 1])
    return batch[:size], len(batch) > size
