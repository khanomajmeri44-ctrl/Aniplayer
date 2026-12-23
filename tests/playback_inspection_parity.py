"""Keep historical observations intact, declaring only the shared probe request."""

import copy


def with_shared_inspection_request(observations, old_fields):
    expected = copy.deepcopy(observations)
    union = (
        "format=duration:stream=index,codec_type,codec_name,pix_fmt,profile,width,height,extradata_size"
        ":stream_tags=language,title,filename,mimetype"
        ":stream_disposition=default,forced,hearing_impaired,visual_impaired,comment,descriptions"
    )
    for observation in expected.values():
        for entry in observation.get("trace", []):
            if entry[0] != "probe":
                continue
            command = entry[1]
            position = command.index("-show_entries") + 1
            assert command[position] == old_fields
            command[position] = union
    return expected
