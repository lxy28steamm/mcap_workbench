"""Read embedded calibration documents without changing the recording."""
import hashlib
from pathlib import Path
from mcap.reader import make_reader


def read_calibrations(path):
    documents = []
    seen = {}

    def add(name, data, source):
        if not any(token in name.lower() for token in ('calibration', 'calib', 'camchain')):
            return
        content = data.decode('utf-8-sig')
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen:
            seen[digest]['sources'].append(source)
            return
        item = {'name': Path(name.replace('\\', '/')).name, 'content': content,
                'sha256': digest, 'sources': [source]}
        seen[digest] = item
        documents.append(item)

    with open(path, 'rb') as stream:
        reader = make_reader(stream, validate_crcs=True)
        for attachment in reader.iter_attachments():
            add(attachment.name, attachment.data, '附件')
        for metadata in reader.iter_metadata():
            content = metadata.metadata.get('content')
            if content is not None:
                add(metadata.metadata.get('filename', metadata.name),
                    content.encode('utf-8'), '元数据')
    return documents
