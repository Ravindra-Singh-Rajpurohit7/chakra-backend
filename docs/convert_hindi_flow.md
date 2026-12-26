# Converting a page to Hindi

**Convert to Hindi** in the editor sends `POST /generator/xml_pages/<id>/convert_hindi/` for the English page. Only maintainers of the page's node can do this.

1. If a conversion of this page is still running, the API says so and does nothing else.
2. It looks in the matching folder of the `Hindi` tree for a page with the same file name. The title doesn't matter, since renaming a page changes its title and not its file name.
3. If there is one, published or only a draft, it answers `409` and changes nothing.
4. Otherwise it creates the Hindi page's draft, and a Celery task (`write_xml_hindi`) translates the English draft, or the published page if there is no draft, into it.
5. The Hindi page goes live when someone publishes it, like any other page.

## Converting again

Converting again replaces the Hindi draft, so every change made in it is lost. To do that anyway, send the request with `force_overwrite` set to true:

```json
{"force_overwrite": true}
```

The published Hindi page stays as it is until the new draft is published.

| Answer | Meaning |
|---|---|
| `200` with `msg` | The conversion has started |
| `200` with `error` | A conversion of this page is already running |
| `409` with `msg` | A Hindi version exists, and `force_overwrite` wasn't sent |
