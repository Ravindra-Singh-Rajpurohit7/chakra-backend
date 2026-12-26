from django.db import migrations, models


def check_duplicate_paths(apps, schema_editor):
    folders = apps.get_model('filemanager', 'Folder').objects.using(schema_editor.connection.alias)
    duplicates = folders.values('path_cache').annotate(total=models.Count('pk')).filter(total__gt=1)
    conflicts = folders.filter(path_cache__in=duplicates.values('path_cache')).order_by('path_cache', 'pk')
    details = [
        f'{path!r} (folder ID {pk}, parent ID {parent})'
        for path, pk, parent in conflicts.values_list('path_cache', 'pk', 'parent_id')
    ]
    if details:
        raise RuntimeError('Resolve duplicate folder paths before retrying migrate:\n' + '\n'.join(details))


class Migration(migrations.Migration):
    dependencies = [('filemanager', '0009_alter_file_upload')]

    operations = [
        migrations.AddField(
            model_name='folder',
            name='path_cache',
            field=models.CharField(max_length=4096, null=True, editable=False),
        ),
        migrations.RunSQL(
            """
            WITH RECURSIVE paths(id, path) AS (
                SELECT id, CAST(folder_name AS text)
                FROM filemanager_folder WHERE parent_id IS NULL
                UNION ALL
                SELECT child.id, paths.path || '/' || child.folder_name
                FROM filemanager_folder child JOIN paths ON child.parent_id = paths.id
            )
            UPDATE filemanager_folder AS folder SET path_cache = paths.path
            FROM paths WHERE folder.id = paths.id
            """,
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.RunPython(check_duplicate_paths, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='folder',
            name='path_cache',
            field=models.CharField(max_length=4096, unique=True, editable=False),
        ),
    ]
