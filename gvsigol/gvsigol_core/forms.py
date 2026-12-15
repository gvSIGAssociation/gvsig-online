'''
Created on 17 jul. 2020

@author: Cesar Martinez Izquierdo
'''

from django import forms
from django.core.validators import RegexValidator
from django.utils.translation import gettext_lazy as _
from gvsigol_core.models import Project
from gvsigol.basetypes import CloneConf
from gvsigol_services.models import Workspace, Server, Datastore
from gvsigol_services import utils as services_utils
from gvsigol_core import utils as core_utils

PERMISSION_CHOICES = (
    (CloneConf.PERMISSION_CLONE, _("Clone project and layer permissions")),
    (CloneConf.PERMISSION_SKIP, _("Don't apply any permission. Cloned layers will become public")),
    )

supported_srs = tuple((x['code'],x['code']+' - '+x['title']) for x in core_utils.get_supported_crs_array())
supported_srs_and_blank = (('', '---------'),) + supported_srs

class ExistingDatastoreChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return '{0}:{1} ({2})'.format(obj.workspace.name, obj.name, obj.get_schema_name())


class CloneProjectForm(forms.Form):
    TARGET_NEW = 'new'
    TARGET_EXISTING = 'existing'
    TARGET_MODE_CHOICES = (
        (TARGET_NEW, _("New workspace and datastore (the tables are copied)")),
        (TARGET_EXISTING, _("Existing datastore (the layers use its tables or views, nothing is copied)")),
    )

    project_title = forms.CharField(required=True,
                                    widget=forms.TextInput(attrs={'placeholder': _("New project title"), 'class': 'form-control'}))
    project_name = forms.CharField(required=True,
                            validators=[
                                RegexValidator(
                                    regex='^[a-z0-9][a-z0-9_]*$',
                                    message=_('must start by a lower case alphanumeric and contain lower case alphanumerics or underscores')
                                ),
                            ],widget=forms.TextInput(attrs={'placeholder': _("New project name"), 'class': 'form-control'}))
    target_mode = forms.ChoiceField(required=False, choices=TARGET_MODE_CHOICES, initial=TARGET_NEW, widget=forms.RadioSelect)
    existing_datastore = ExistingDatastoreChoiceField(required=False,
                                        queryset=Datastore.objects.filter(type='v_PostGIS').select_related('workspace').order_by('workspace__name', 'name'),
                                        widget=forms.Select(attrs={'class': 'form-control'}))
    target_workspace = forms.CharField(required=False,
                                        validators=[
                                            RegexValidator(
                                                regex='^[a-z0-9][a-z0-9_]*$',
                                                message=_('must start by a lower case alphanumeric and contain lower case alphanumerics or underscores')
                                            ),
                                        ],
                                        max_length=63,widget=forms.TextInput(attrs={'placeholder': _('Target workspace name'), 'class': 'form-control'}))
    target_datastore = forms.CharField(required=False,
                                        validators=[
                                            RegexValidator(
                                                regex='^[a-z0-9][a-z0-9_]*$',
                                                message=_('must start by a lower case alphanumeric and contain lower case alphanumerics or underscores')
                                            ),
                                        ],
                                        max_length=63,widget=forms.TextInput(attrs={'placeholder': _('Target datastore and database schema name'), 'class': 'form-control'}))
    target_server = forms.CharField(required=True,
                            validators=[
                                RegexValidator(
                                    regex='^[0-9]+$',
                                    message=_('numeric value required')
                                ),
                            ])
    copy_data = forms.BooleanField(required=False, initial=False)
    permission_choice = forms.ChoiceField(required=True, choices=PERMISSION_CHOICES, initial=CloneConf.PERMISSION_CLONE, widget=forms.Select(attrs={'class':'form-control'}))

    def clean_project_name(self):
        data = self.cleaned_data['project_name']
        if Project.objects.filter(name=data).exists():
            self.add_error('project_name', _('Project exists'))
        return data
    def clean_target_mode(self):
        return self.cleaned_data.get('target_mode') or self.TARGET_NEW
    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('target_mode') == self.TARGET_EXISTING:
            if not cleaned_data.get('existing_datastore'):
                self.add_error('existing_datastore', _('This field is required.'))
            return cleaned_data
        # nuevo workspace y datastore
        for field in ('target_workspace', 'target_datastore'):
            if field not in self.errors and not cleaned_data.get(field):
                self.add_error(field, _('This field is required.'))
        target_workspace = cleaned_data.get('target_workspace')
        if target_workspace and Workspace.objects.filter(name=target_workspace).exists():
            self.add_error('target_workspace', _('Workspace exists'))
        target_datastore = cleaned_data.get('target_datastore')
        if target_datastore and services_utils.check_schema_exists(target_datastore):
            self.add_error('target_datastore', _('Database schema exists'))
        return cleaned_data
    def clean_target_server(self):
        data = self.cleaned_data['target_server']
        try:
            data = Server.objects.get(pk=data)
        except:
            self.add_error("target_server", _('Server does not exist'))
        return data

class getSupportedSRS(forms.Form):
    srs = forms.ChoiceField(label=_('SRS'), required=True, choices=supported_srs_and_blank, widget=forms.Select(attrs={'class' : 'form-control js-example-basic-single'}))

