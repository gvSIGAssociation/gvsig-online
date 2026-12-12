function validateRegex(pattern) {
  return /^[a-zA-Z_@][a-zA-Z0-9_@]*$/.test(pattern);
}

function normalizeFieldType(fieldType) {
  return String(fieldType || "")
    .trim()
    .toLowerCase()
    .replace(/-/g, "_")
    .replace(/_/g, " ")
    .replace(/\s+/g, " ");
}

function getFieldCalculationConflict(fieldType, calculation, calculationLabel) {
  if (!calculation) {
    return null;
  }
  var ftype = normalizeFieldType(fieldType);
  var calcText = [calculation, calculationLabel]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  var conflictMsg = gettext(
    "There is a conflict between the field type and the selected trigger."
  );
  var enumLike = {
    enumeration: true,
    "multiple enumeration": true,
    form: true,
    "cd json": true,
  };
  var numericTypes = {
    integer: true,
    bigint: true,
    smallint: true,
    double: true,
    "double precision": true,
    numeric: true,
    decimal: true,
    real: true,
    float: true,
    float4: true,
    float8: true,
    int2: true,
    int4: true,
    int8: true,
    serial: true,
    bigserial: true,
    smallserial: true,
  };
  var textTypes = {
    "character varying": true,
    varchar: true,
    character: true,
    char: true,
    text: true,
  };
  var numericHints = [
    "area",
    "length",
    "perimeter",
    "longitud",
    "perimetro",
    "coord",
    "st_x",
    "st_y",
    "st_z",
    "gol_area",
    "calc_area",
    "calc_length",
    "calc_perimeter",
  ];
  var textHints = ["geocoder", "address", "direccion", "cartociudad"];

  if (enumLike[ftype]) {
    return conflictMsg;
  }
  if (numericHints.some(function (hint) { return calcText.indexOf(hint) !== -1; })) {
    if (!numericTypes[ftype]) {
      return conflictMsg;
    }
  }
  if (textHints.some(function (hint) { return calcText.indexOf(hint) !== -1; })) {
    if (!textTypes[ftype]) {
      return conflictMsg;
    }
  }
  return null;
}

function showFieldError(message) {
  var suffix = /\.$/.test(message) ? "" : ".";
  var error =
    '<p class="text-muted" style="color: #ff0000; padding: 10px;">* ' +
    message +
    suffix +
    "</p>";
  $("#field-errors").empty();
  $("#field-errors").append(error);
}

function getFieldTypes(enableEnums, enableForms) {
  var fieldTypes = [
    {
      key: "character_varying",
      value: pgettext("field type", "Text"),
    },
    {
      key: "integer",
      value: pgettext("field type", "Integer"),
    },
    {
      key: "double",
      value: pgettext("field type", "Double"),
    },
    {
      key: "boolean",
      value: pgettext("field type", "Boolean"),
    },
    {
      key: "date",
      value: pgettext("field type", "Date"),
    },
    {
      key: "time",
      value: pgettext("field type", "Time"),
    },
    {
      key: "timestamp",
      value: pgettext("field type", "Timestamp"),
    },
    {
      key: "bigint",
      value: pgettext("field type", "BigInt"),
    },
    {
      key: "smallint",
      value: pgettext("field type", "SmallInt"),
    },
    {
      key: "cd_json",
      value: pgettext("field type", "Complex type: JSON"),
    },
    {
      key: "link",
      value: pgettext("field type", "Link"),
    },
  ];
  if (enableEnums) {
    fieldTypes.push({
      key: "enumeration",
      value: pgettext("field type", "Enumeration"),
    });

    fieldTypes.push({
      key: "multiple_enumeration",
      value: pgettext("field type", "Multiple enumeration"),
    });
  }
  if (enableForms) {
    fieldTypes.push({
      key: "form",
      value: pgettext("field type", "Form"),
    });
  }
  return fieldTypes;
}

function getFieldTypeOptions(
  field_name,
  field_type,
  mode,
  id,
  defaultValue,
  enumerations,
  forms,
  fieldNames
) {
  var ui = "";
  ui += '<div id="div-field-options" class="row">';
  ui += '<div class="col-md-12 form-group">';
  if (field_type == "enumeration") {
    ui += "<label>" + gettext("Select enumeration") + "</label>";
    ui += '<select id="field-default-value-' + id + '" class="form-control">';
    var e;
    for (var i = 0; i < enumerations.length; i++) {
      e = enumerations[i];
      if (e.id == defaultValue) {
        ui += '<option selected value="' + e.id + '">' + e.title + "</option>";
      } else {
        ui += '<option  value="' + e.id + '">' + e.title + "</option>";
      }
    }
    ui += "</select>";
  } else if (field_type == "multiple_enumeration") {
    ui += "<label>" + gettext("Select multiple enumeration") + "</label>";
    ui += '<select id="field-default-value-' + id + '" class="form-control">';
    var e;
    for (var i = 0; i < enumerations.length; i++) {
      e = enumerations[i];
      if (e.id == defaultValue) {
        ui += '<option selected value="' + e.id + '">' + e.title + "</option>";
      } else {
        ui += '<option value="' + e.id + '">' + e.title + "</option>";
      }
    }
    ui += "</select>";
  } else if (field_type === "link") {
    ui += "<div><label>Selecciona la carpeta</label></div>";
    ui += "<div style='margin-top: 5px;'>";
    ui += '<button id="select-file-button" type="button" class="btn btn-default">Carpeta</button>';
    var currentFolder = "Ninguna carpeta seleccionada";
    if (mode === "update" && window.currentFieldConfig && window.currentFieldConfig.type_params) {
      currentFolder = window.currentFieldConfig.type_params.base_folder || "Ninguna carpeta seleccionada";
    }
    ui += '<span id="selected-folder-text" style="margin-left: 10px;">' + currentFolder + '</span></div>';
    ui += "<div style='margin-top: 10px;'><label>Selecciona el campo</label></div>";

    ui += "<select  id='field-link-select' class='form-control'>";

    // Obtener campos disponibles
    var availableFields = [];
    if (mode === "update") {
      // En modo update, intentar obtener campos desde la tabla actual
      $('#field-list-table-body tr').each(function() {
        var fieldName = $(this).find('input[name^="field-name-"]').val();
        if (fieldName && fieldName.trim() !== '' && fieldName !== field_name) {
          availableFields.push(fieldName);
        }
      });
      
      if (availableFields.length === 0 && fieldNames && fieldNames.length > 0) {
        for (var i = 0; i < fieldNames.length; i++) {
          if (fieldNames[i] !== field_name) {
            availableFields.push(fieldNames[i]);
          }
        }
      }
    } else {
      if (fieldNames && fieldNames.length > 0) {
        for (var i = 0; i < fieldNames.length; i++) {
          if (fieldNames[i] !== field_name) {
            availableFields.push(fieldNames[i]);
          }
        }
      } else {
        $('#field-list-table-body tr').each(function() {
          var fieldName = $(this).find('input[name^="field-name-"]').val();
          if (fieldName && fieldName.trim() !== '' && fieldName !== field_name) {
            availableFields.push(fieldName);
          }
        });
      }
    }

    if (availableFields && availableFields.length > 0) {
      for (var i = 0; i < availableFields.length; i++) {
        var f = availableFields[i];
        var selected = "";
        if (mode === "update" && window.currentFieldConfig && window.currentFieldConfig.type_params) {
          if (f === window.currentFieldConfig.type_params.related_field) {
            selected = " selected";
          }
        }
        ui += '<option value="' + f + '"' + selected + '>' + f + "</option>";
      }
    } else {
      ui += '<option value="">No hay campos disponibles</option>';
    }

    ui += "</select>";
    
    if (typeof window.setLinkFieldConfig === 'function') {
      window.setLinkFieldConfig();
    }
    
    // Inicializar el valor por defecto
    setTimeout(function() {
      if (mode === "update" && window.currentFieldConfig && window.currentFieldConfig.type_params) {
        // Si estamos editando, usar el valor existente
        var defaultRelatedField = window.currentFieldConfig.type_params.related_field;
        if (defaultRelatedField) {
          $('#field-link-select').val(defaultRelatedField);
          if (typeof window.updateLinkFieldParams === 'function') {
            window.updateLinkFieldParams('related_field', defaultRelatedField);
          }
        }
      } else if (mode === "create") {
        // Si estamos creando, usar el primer campo disponible del select
        var firstOption = $('#field-link-select option:first');
        if (firstOption.length > 0 && firstOption.val() !== "") {
          var firstField = firstOption.val();
          $('#field-link-select').val(firstField);
          if (typeof window.updateLinkFieldParams === 'function') {
            window.updateLinkFieldParams('related_field', firstField);
          }
        }
      }
    }, 50);
  } else if (field_type == "form") {
    ui += "<label>" + gettext("Select form") + "</label>";
    ui += '<select id="field-default-value-' + id + '" class="form-control">';
    var f;
    for (var i = 0; i < forms.length; i++) {
      f = forms[i];
      if (f.name == defaultValue) {
        ui +=
          '<option selected value="' + f.name + '">' + f.title + "</option>";
      } else {
        ui += '<option value="' + f.name + '">' + f.title + "</option>";
      }
    }
    ui += "</select>";
  }
  ui += "</div>";
  ui += "</div>";
  
  $(document).on('click', '#select-file-button', function(e) {
    window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");
  });
  
  $(document).on('change', '#field-link-select', function(e) {
    if (typeof window.updateLinkFieldParams === 'function') {
      window.updateLinkFieldParams('related_field', $(this).val());
    }
  });
  
  window.filemanagerCallback = function(url) {
    // Update the UI text
    var folderPath = "data/" + url + "/";
    document.getElementById("selected-folder-text").textContent = folderPath;
    
    if (typeof window.updateLinkFieldParams === 'function') {
      window.updateLinkFieldParams('base_folder', folderPath);
    }
  }; 
  return ui;
}

function updateAddFieldButton(id) {
  if ($("#field-name-" + id).val()) {
  }
}

function createModalContent(fid, mode, title, config, fieldNames) {
  var enumerations = config.enumerations;
  var forms = config.forms;
  var enableEnums = config.enableEnums;
  var enableForms = config.enableForms;
  var triggerProcedures = config.triggerProcedures || [];
  var fieldTypes = getFieldTypes(enableEnums, enableForms);
  var modalSelector = config.modalSelector || "#modal-new-field";
  $(modalSelector).find(".modal-body").empty();
  $(modalSelector).find(".modal-title").text(title);

  var id = Math.random().toString(36).slice(2);
  var ui = "";

  var field = null;
  if (mode == "update") {
    field = getFieldById(fid);
  }
  
  
  window.currentFieldConfig = {
    gvsigol_type: "",
    type_params: {},
    field_format: {}
  };
  
  // Si estamos editando un campo existente, preservar su configuración
  if (mode == "update" && field) {
    window.currentFieldConfig.gvsigol_type = field.gvsigol_type || "";
    window.currentFieldConfig.type_params = field.type_params || {};
    window.currentFieldConfig.field_format = field.field_format || {};
  }

  ui += '<div id="field-errors" class="row">';
  ui += "</div>";

  ui += '<div class="row">';
  ui += '<div class="col-md-12 form-group">';
  ui += "<label>" + gettext("Select type") + "</label>";
  ui += '<select id="field-db-type" class="form-control">';
  for (var i = 0; i < fieldTypes.length; i++) {
    if (field && fieldTypes[i].key == field.type) {
      ui +=
        '<option selected value="' +
        fieldTypes[i].key +
        '">' +
        fieldTypes[i].value +
        "</option>";
    } else {
      ui +=
        '<option value="' +
        fieldTypes[i].key +
        '">' +
        fieldTypes[i].value +
        "</option>";
    }
  }

  ui += "</select>";
  ui += "</div>";
  ui += "</div>";
  ui += '<div class="row">';
  ui += '<div class="col-md-12 form-group">';
  ui += "<label>" + gettext("Field name") + "</label>";
  if (mode == "create") {
    ui +=
      '<input type="text" id="field-name" name="field-name" class="form-control">';
  } else if (mode == "update") {
    var fieldNameValue = field ? field.name : (fid || "");
    ui +=
      '<input type="text" id="field-name" name="field-name" class="form-control" value="' +
      fieldNameValue +
      '">';
  }
  ui += "</div>";
  ui += "</div>";

  var calculation_checked = "";
  if (mode == "create") {
    ui += '<div id="div-field-options">';
    ui += "</div>";
  } else if (mode == "update") {
    var fieldNameForOptions = field ? field.name : (fid || "");
    ui += getFieldTypeOptions(
      fieldNameForOptions,
      field.type,
      mode,
      id,
      field.enumkey,
      enumerations,
      forms,
      fieldNames
    );
    if (field.calculation) {
      calculation_checked = " checked";
    }
  }

  ui += '<div class="row form-group">';
  ui += '<div class="col-md-3 checkbox">';
  ui +=
    '<label><input id="field-calculated" type="checkbox" value="calculated" ' +
    calculation_checked +
    ">" +
    gettext("Calculated") +
    "</label>";
  ui += "</div>";
  ui += '<div class="col-md-9">';
  ui += '<select id="field-calculation" class="form-control" disabled>';
  ui += '<option value="">' + gettext("Select a calculation...") + '</option>';
  var procedure;
  for (var i = 0; i < triggerProcedures.length; i++) {
    procedure = triggerProcedures[i];
    var dataAttrs = '';
    if (procedure.type === 'connection_trigger') {
      dataAttrs = ' data-type="connection_trigger" data-trigger-id="' + procedure.trigger_id + '"';
    } else {
      dataAttrs = ' data-type="procedure"';
    }
    if (field && procedure.id == field.calculation) {
      ui +=
        '<option value="' +
        procedure.id +
        '"' + dataAttrs + ' selected>' +
        procedure.label +
        "</option>";
    } else {
      ui +=
        '<option value="' + procedure.id + '"' + dataAttrs + '>' + procedure.label + "</option>";
    }
  }
  ui += "</select>";
  ui += "</div>";
  ui += "</div>";

  $(modalSelector).find(".modal-body").append(ui);

  var buttons = "";
  buttons +=
    '<button id="add-field-cancel" type="button" class="btn btn-default" data-dismiss="modal">' +
    gettext("Cancel") +
    "</button>";
  if (mode == "create") {
    buttons +=
      '<button id="add-field-accept" type="button" class="btn btn-default" disabled>' +
      gettext("Save field") +
      "</button>";
  } else if (mode == "update") {
    buttons +=
      '<button id="update-field-accept" data-fieldid="' +
      field.id +
      '" type="button" class="btn btn-default">' +
      gettext("Edit field") +
      "</button>";
  }

  $(modalSelector).find(".modal-footer").empty();
  $(modalSelector).find(".modal-footer").append(buttons);


	

  $("#field-db-type").on("change", function (e) {
    
    var dvFieldOptions = getFieldTypeOptions(
      "",
      $("#field-db-type").val(),
      "create",
      id,
      null,
      enumerations,
      forms,
      fieldNames
    );
    $("#div-field-options").replaceWith(dvFieldOptions);
  });
  $("#field-calculated").change(function (evt) {
    if (evt.currentTarget.checked) {
      document.getElementById("field-calculation").disabled = false;
    } else {
      document.getElementById("field-calculation").disabled = true;
    }
  });



  $("#add-field-accept").on("click", function () {
    var name = $("#field-name").val().toLowerCase();
    var type = $("#field-db-type").val();
    var enumkey = $("#field-default-value-" + id).val();
    var calculated = document.getElementById("field-calculated").checked;
    var calculation = "";
    var calculationLabel = "";
    var isConnectionTrigger = false;
    var connectionTriggerId = null;
    
    if (calculated) {
      calculation = $("#field-calculation").val();
      // Validar que se ha seleccionado un cálculo
      if (!calculation) {
        var error =
          '<p class="text-muted" style="color: #ff0000; padding: 10px;">* ' +
          gettext("Please select a calculation for the calculated field") +
          ".</p>";
        $("#field-errors").empty();
        $("#field-errors").append(error);
        return;
      }
      calculationLabel = $("#field-calculation option:selected").text();
      var selectedOption = $("#field-calculation option:selected");
      isConnectionTrigger = selectedOption.data('type') === 'connection_trigger';
      if (isConnectionTrigger) {
        connectionTriggerId = selectedOption.data('trigger-id');
      }
    }

    if (validateRegex(name)) {
      var conflict = getFieldCalculationConflict(type, calculation, calculationLabel);
      if (conflict) {
        showFieldError(conflict);
        return;
      }
      var gvsigolType = "";
      var typeParams = {};
      
      if (type === "link") {
        gvsigolType = "link";
        typeParams = window.currentFieldConfig ? window.currentFieldConfig.type_params || {} : {};
      }
      
      // Si es un trigger de conexión, primero crear el campo y luego asignar el trigger
      console.log('isConnectionTrigger:', isConnectionTrigger, 'connectionTriggerId:', connectionTriggerId, 'config.layerId:', config.layerId);
      if (isConnectionTrigger && connectionTriggerId && config.layerId) {
        var field = {
          id: id,
          name: name,
          type: type,
          enumkey: enumkey,
          calculation: '', // No usar el calculation tradicional
          calculationLabel: calculationLabel,
          gvsigol_type: gvsigolType,
          type_params: typeParams,
          connectionTriggerId: connectionTriggerId
        };
        
        console.log('Calling addFieldWithConnectionTrigger with:', field, config.layerId, connectionTriggerId);
        // Llamar a addFieldWithConnectionTrigger que creará el campo y asignará el trigger
        addFieldWithConnectionTrigger(field, config.layerId, connectionTriggerId);
        $(modalSelector).modal("hide");
      } else {
        var field = {
          id: id,
          name: name,
          type: type,
          enumkey: enumkey,
          calculation: calculation,
          calculationLabel: calculationLabel,
          gvsigol_type: gvsigolType,
          type_params: typeParams
        };
        addField(field);
        $(modalSelector).modal("hide");
      }
    } else {
      showFieldError(
        gettext(
          "Invalid name: Identifiers must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers"
        )
      );
    }
  });

  $("#update-field-accept").on("click", function () {
    var name = $("#field-name").val();
    var type = $("#field-db-type").val();
    var enumkey = $("#field-default-value-" + id).val();
    var calculated = document.getElementById("field-calculated").checked;
    if (calculated) {
      var calculation = $("#field-calculation").val();
      var calculationLabel = $("#field-calculation option:selected").text();
    } else {
      var calculation = "";
      var calculationLabel = "";
    }

    if (validateRegex(name)) {
      var conflict = getFieldCalculationConflict(type, calculation, calculationLabel);
      if (conflict) {
        showFieldError(conflict);
        return;
      }
      var gvsigolType = "";
      var typeParams = {};
      
      if (type === "link") {
        gvsigolType = "link";
        typeParams = window.currentFieldConfig ? window.currentFieldConfig.type_params || {} : {};
      }
      
      var field = {
        id: this.dataset.fieldid,
        name: name,
        type: type,
        enumkey: enumkey,
        calculation: calculation,
        calculationLabel: calculationLabel,
        gvsigol_type: gvsigolType,
        type_params: typeParams
      };

      updateField(field);

      $(modalSelector).modal("hide");
    } else {
      showFieldError(
        gettext(
          "Invalid name: Identifiers must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers"
        )
      );
    }
  });

  $("#field-name").on("change keyup", function () {
    if ($("#field-name").val()) {
      var acceptButton = document.getElementById("add-field-accept") || document.getElementById("update-field-accept");
      if (acceptButton) {
        acceptButton.disabled = false;
      }
    } else {
      var acceptButton = document.getElementById("add-field-accept") || document.getElementById("update-field-accept");
      if (acceptButton) {
        acceptButton.disabled = true;
      }
    }
  });

  $(modalSelector).modal("show");
}

window.setLinkFieldConfig = function() {
  if (window.currentFieldConfig) {
    window.currentFieldConfig.gvsigol_type = "link";
    window.currentFieldConfig.type_params = window.currentFieldConfig.type_params || {};
  }
};

window.updateLinkFieldParams = function(param, value) {
  if (window.currentFieldConfig && window.currentFieldConfig.type_params) {
    window.currentFieldConfig.type_params[param] = value;
  }
};

// Función para añadir un campo y asignarle un trigger de conexión
function addFieldWithConnectionTrigger(field, layerId, triggerId) {
  console.log('addFieldWithConnectionTrigger called:', field, layerId, triggerId);
  
  // Usar una sola llamada al servidor que crea el campo Y asigna el trigger
  $.ajax({
    type: 'POST',
    url: '/gvsigonline/services/api/field_add_with_trigger/',
    beforeSend: function(xhr) {
      xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
    },
    data: {
      'field_name': field.name,
      'field_type': field.type,
      'layer_id': layerId,
      'trigger_id': triggerId
    },
    success: function(response) {
      console.log('Field + trigger response:', response);
      if (response.success) {
        if (typeof messageBox !== 'undefined') {
          messageBox.show('info', gettext('Field created and trigger assigned successfully'));
          $('#modal-error').on('hidden.bs.modal', function(e) {
            window.location.reload();
          });
        } else {
          window.location.reload();
        }
      } else {
        if (typeof messageBox !== 'undefined') {
          messageBox.show('error', response.error || gettext('Error creating field with trigger'));
        } else {
          alert(response.error || gettext('Error creating field with trigger'));
        }
        window.location.reload();
      }
    },
    error: function(jqXHR) {
      console.error('Error:', jqXHR.responseText);
      var error = gettext('Error creating field with trigger');
      var errorType = null;
      try {
        var resp = JSON.parse(jqXHR.responseText);
        error = resp.error || error;
        errorType = resp.error_type;
      } catch(e) {}
      if (typeof messageBox !== 'undefined') {
        if (errorType === 'syntax_error') {
          messageBox.showMultiLine('error', [
            gettext('SQL syntax error in trigger. Please check the trigger code and fix it before assigning.'),
            error
          ]);
          // No recargar: el usuario debe ir a corregir el trigger primero
        } else {
          messageBox.show('error', error);
          window.location.reload();
        }
      } else {
        alert(error);
        window.location.reload();
      }
    }
  });
}
