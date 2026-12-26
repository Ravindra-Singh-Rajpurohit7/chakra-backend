import os
import shutil

from django.conf import settings
from django.contrib.contenttypes.fields import GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Model, OuterRef, Q, Subquery, Value
from django.db.models.functions import Concat, Substr
from django.db.models.signals import post_delete, post_save, pre_delete
from django.utils.translation import gettext_lazy as _

from chakra_auth.models import Permission
from chakra_backend.settings import PERSONAL_ROOT
from confman.models import Shorturl
from confman.signals.josh_folder_update import create_josh_config


class Folder(Model):
    """
    This model holds basic properties of a folder
    """

    folder_name = models.CharField(
        max_length=255,
    )
    # A path identifies one folder, including when resolving inherited permissions.
    path_cache = models.CharField(max_length=4096, unique=True, editable=False)
    parent = models.ForeignKey(
        'self',
        null=True,
        blank=True,
        related_name='folders',
        on_delete=models.CASCADE,
    )

    is_website_uploadable = models.BooleanField(default=True)

    permissions = GenericRelation(Permission, related_query_name='folders')
    josh_shorturls = GenericRelation(Shorturl, related_query_name='josh_folders')

    class Meta:
        app_label = 'filemanager'

    def __str__(self):
        """
        Return the string representation of the model
        :return: the string representation of the model
        """

        return f'{self.id}: {self.folder_name}--{self.relative_path}'

    def get_path(self):
        if not self._state.adding:
            return self.path_cache
        if self.parent is None:
            return self.folder_name
        return os.path.join(self.parent.get_path(), self.folder_name)

    @property
    def relative_path(self):
        return os.path.join(self.get_path())

    @property
    def path(self):
        return os.path.join(settings.PERSONAL_ROOT, self.get_path())

    def ancestors(self):
        """Include this folder. Compare complete paths, never partial folder names."""
        path = self.get_path()
        paths = [path]
        while '/' in path:
            path = path.rsplit('/', 1)[0]
            paths.append(path)
        return Folder.objects.filter(path_cache__in=paths)

    @property
    def maintainers(self):
        # Site roots are outside the node-maintainer hierarchy.
        nodes = self.ancestors().exclude(parent=None)
        return Permission.objects.filter(content_type=ContentType.objects.get_for_model(Folder), object_id__in=nodes)

    @property
    def descendents(self):
        return Folder.objects.filter(path_cache__startswith=self.get_path() + '/')

    def clean(self):
        if os.path.exists(self.path):
            raise ValidationError(_('folder with same name already exists'))

    @transaction.atomic
    def save(self, *args, **kwargs):
        override = kwargs.pop('overide', None)
        fields = kwargs.get('update_fields')
        if fields is not None and not {'folder_name', 'parent', 'parent_id'}.intersection(fields):
            return super().save(*args, **kwargs)

        previous = None
        name, parent_id = self.folder_name, self.parent_id
        if not self._state.adding:
            previous = Folder.objects.select_for_update().get(pk=self.pk)
            if fields is not None:
                if 'folder_name' not in fields:
                    name = previous.folder_name
                if not {'parent', 'parent_id'}.intersection(fields):
                    parent_id = previous.parent_id
                kwargs['update_fields'] = {*fields, 'path_cache'}

        self.path_cache = name
        if parent_id is not None:
            parent = Folder.objects.select_for_update().get(pk=parent_id)
            if previous and (parent.pk == self.pk or parent.path_cache.startswith(previous.path_cache + '/')):
                raise ValidationError(_('Cannot move a folder into itself or its descendants'))
            self.path_cache = os.path.join(parent.path_cache, name)
        if override is None:
            self.clean()
        super().save(*args, **kwargs)
        if previous and previous.path_cache != self.path_cache:
            self.update_children_paths(previous.path_cache)

    def update_children_paths(self, old_path):
        from filemanager.models import File

        # Replace the leading path only, even if it occurs again further down.
        Folder.objects.filter(path_cache__startswith=old_path + '/').update(
            path_cache=Concat(Value(self.path_cache), Substr('path_cache', len(old_path) + 1))
        )
        folder_path = Folder.objects.filter(pk=OuterRef('folder_id')).values('path_cache')
        File.objects.filter(Q(folder=self) | Q(folder__in=self.descendents)).update(
            upload=Concat(Subquery(folder_path), Value('/'), 'file_name')
        )


def remove_folder(sender, instance, **kwargs):
    destination = instance.get_path()
    try:
        path = os.path.join(
            PERSONAL_ROOT,
            destination,
        )
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def make_empty_folder(sender, instance, **kwargs):
    created = kwargs.get('created', True)
    if created:
        path = os.path.join(settings.PERSONAL_ROOT, instance.get_path())
        os.makedirs(path, exist_ok=True)


pre_delete.connect(remove_folder, sender=Folder)
post_save.connect(make_empty_folder, sender=Folder)
post_save.connect(create_josh_config, sender=Folder)
post_delete.connect(create_josh_config, sender=Folder)
