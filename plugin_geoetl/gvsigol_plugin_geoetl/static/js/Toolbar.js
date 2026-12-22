idRestore = []

function validateEtlPeriodicSchedule() {
	if (!$("#repeat_periodically").is(':checked')) {
		return true;
	}
	var day = $("#ws-program-day").val();
	var programUnit = $("#ws-program-unit").val();
	var intervalVal = $("#ws-program-interval").val();
	var timeVal = ($("#ws-program-time").val() || '').trim();

	if (day === 'every') {
		if (!programUnit || programUnit === 'empty') {
			messageBox.show('error', gettext('Select a time unit (minutes, hours or days).'));
			return false;
		}
		var n = parseInt(intervalVal, 10);
		if (!intervalVal || isNaN(n) || n < 1) {
			messageBox.show('error', gettext('Enter a valid interval number (1 or greater).'));
			return false;
		}
	} else if (!timeVal) {
		messageBox.show('error', gettext('Enter a time of day (HH:mm:ss).'));
		return false;
	}
	return true;
}

function showEtlSaveError(xhr, fallbackMsg) {
	var msg = fallbackMsg || gettext('Could not save the workspace.');
	try {
		var data = JSON.parse(xhr.responseText);
		if (data.error) {
			msg = data.error;
		}
	} catch (e) {}
	messageBox.show('error', msg);
}

gvsigolETL.Toolbar = Class.extend({

	init:function(elementId, view)
	{
		this.html = $("#"+elementId);
		this.view = view;

		// register this class as event listener for the bar
		// CommandStack. This is required to update the state of
		// the Undo/Redo Buttons.
		view.getCommandStack().addEventListener(this);

		// Register a Selection listener for the state hnadling
		// of the Delete Button
		view.on("select", $.proxy(this.onSelectionChanged,this));

		// Inject the new empty canvas Button
		this.emptyButton  = $('<button id="button-new-empty-canvas" class="btn-pl-add btn-pl-add--outline"><i class="fa fa-file-o"></i>' + gettext('New') + '</button>');
		this.html.append(this.emptyButton);
		this.emptyButton.click( function() {

			$('#modal-new-empy-canvas').modal('show')

			$('#button-empty-canvas-accept').click(function() {
				location.href = '/gvsigonline/etl/etl_canvas/';

			})

		});


		// Inject the SAVE Button
		this.saveButton  = $('<button id="button-save" class="btn-pl-add btn-pl-add--secondary"><i class="fa fa-save"></i>' + gettext('Save') + '</button>');
		this.html.append(this.saveButton);
		this.saveButton.off('click').on('click', function() {
			var searcheableRoleList = null;
			var id_wks= $(".modal-body #etl_id").val();
			if (id_wks == ""){
				id_wks=0; //todavia no se guardó el wks, es nuevo
			}
			$.ajax({
				type: 'POST',
				async: false,
				url: '/gvsigonline/etl/permissons_tab/' + id_wks + '/',
				beforeSend: function (xhr) {
					xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
				},
				success: function(data){
					document.getElementById("permission").innerHTML = data;
					searcheableRoleList = new List('read-list-box', {
						valueNames: ['product-title'],
						listClass:'list',
						searchClass: 'search',
						page: 5,
						pagination: false
					});
				}
				,error: function() {
				}
			});

			$('#dialog-save').modal('show')

			$("#save-etl, #save-etl-new").prop("disabled",false)
			$('#save-etl, #save-etl-new').attr('data-toggle','');

			var writer = new draw2d.io.json.Writer();

			writer.marshal(view, function(json){

				for(i=0;i<json.length;i++){
					if (json[i] == null){
						$("#save-etl, #save-etl-new").prop("disabled",true);
						$('#save-etl, #save-etl-new').attr('data-toggle','tooltip');
						break;
					}
				}
			});

			$('#save-etl').off('click').on('click', function() {
				saveWorkspace(false);
			});
			$('#save-etl-new').off('click').on('click', function() {
				saveWorkspace(true);
			});

			function saveWorkspace(asNew) {
				if (!validateEtlPeriodicSchedule()) {
					return;
				}
				var formWorkspace = new FormData();
				var workspaceId = asNew ? '' : $('#etl_id').val();

				formWorkspace.append('id', workspaceId)
				formWorkspace.append('name', $('#etl_name').val())
				formWorkspace.append('description', $('#etl_desc').val())

				formWorkspace.append('username', username)

				if($("#repeat_periodically").is(':checked')){
					formWorkspace.append("checked", true)
				} else {
					formWorkspace.append("checked", false)
				}

				if($("#change_superuser").is(':checked')){
					formWorkspace.append("superuser", true)
				} else {
					formWorkspace.append("superuser", false)
				}

				formWorkspace.append("day", $("#ws-program-day").val())
				formWorkspace.append("time", $("#ws-program-time").val())
				formWorkspace.append("interval", $("#ws-program-interval").val())
				formWorkspace.append("unit", $("#ws-program-unit").val())


				// access using the List since some elements are hidden and not available in the DOM
				var assigned_edit_roles = [];
				var assigned_execute_roles = [];
				var assigned_restricted_edit_roles = [];
				if (searcheableRoleList != null) {
					for(var i=0; i<searcheableRoleList.items.length; i++){
						var item = searcheableRoleList.items[i];
						var ws_edit_checkbox = $(item.elm).find(".ws-edit-checkbox").first();
						if (ws_edit_checkbox.is(":checked")) {
							var id = ws_edit_checkbox.attr("id");
							var nombre=	id.split("-")[2];
							assigned_edit_roles.push(nombre);
						}
						var ws_execute_checkbox = $(item.elm).find(".ws-execute-checkbox").first();
						if (ws_execute_checkbox.is(":checked")) {
							var id = ws_execute_checkbox.attr("id");
							var nombre=	id.split("-")[2];
							assigned_execute_roles.push(nombre);
						}
						var ws_restricted_edit_checkbox = $(item.elm).find(".ws-restricted-edit-checkbox").first();
						if (ws_restricted_edit_checkbox.is(":checked")) {
							var id = ws_restricted_edit_checkbox.attr("id");
							var nombre=	id.split("-")[2];
							assigned_restricted_edit_roles.push(nombre);
						}
					}
				}

				formWorkspace.append("editRoles",JSON.stringify(assigned_edit_roles));
				formWorkspace.append("executeRoles",JSON.stringify(assigned_execute_roles));
				formWorkspace.append("restrictedEditRoles",JSON.stringify(assigned_restricted_edit_roles));

				writer.marshal(view, function(json){

					jsonCanvas = JSON.stringify(json)

					formWorkspace.append('workspace',jsonCanvas)
				});

				if (workspaceId == ''){

					$.ajax({
						type: 'POST',
						url: '/gvsigonline/etl/etl_workspace_add/',
						data: formWorkspace,
						beforeSend:function(xhr){
							xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
						},
						cache: false,
						contentType: false,
						processData: false,
						success: function (response) {
							try {
								var data = typeof response === 'string' ? JSON.parse(response) : response;
								if (data && data.error) {
									messageBox.show('error', data.error);
									return;
								}
								if (data && data.exists === 'true') {
									$('#dialog-save').modal('hide');
									$('#modal-ws-exists').modal('show');
									return;
								}
							} catch (e) {}
							$('#dialog-save').modal('hide');
							location.href = '/gvsigonline/etl/etl_workspace_list/';
						},
						error: function(xhr) {
							showEtlSaveError(xhr, gettext('Could not save the workspace.'));
						}
					});
				} else {
					$('#dialog-save').modal('hide')

					$('#modal-overwrite-workspace-etl').modal('show')

					$('#button-overwrite-workspace-accept').off('click').on('click', function() {

					$('#modal-overwrite-workspace-etl').modal('hide')

						$.ajax({
							type: 'POST',
							url: '/gvsigonline/etl/etl_workspace_update/',
							data: formWorkspace,
							beforeSend:function(xhr){
								xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
							},
							cache: false,
							contentType: false,
							processData: false,
							success: function(response) {
								try {
									var data = typeof response === 'string' ? JSON.parse(response) : response;
									if (data && data.error) {
										messageBox.show('error', data.error);
										return;
									}
									if (data && data.exists === 'true') {
										$('#modal-overwrite-workspace-etl').modal('hide');
										$('#modal-ws-exists').modal('show');
										return;
									}
								} catch (e) {}
								$('#modal-overwrite-workspace-etl').modal('hide');
								$('#modal-update-workspace-etl').modal('hide');
								location.href = '/gvsigonline/etl/etl_workspace_list/';
							},
							error: function(xhr) {
								showEtlSaveError(xhr, gettext('Could not save the workspace.'));
							}
						});
					});
				}
			}
		});

		// Inject the RUN Button (status lives in #etl-run-status-dock on the canvas)
		this.runButton  = $('<button id="button-run" class="btn-pl-add"><i class="fa fa-play"></i>' + gettext('Run') + '</button>');
		this.html.append(this.runButton);

		// Inject the OPEN INSPECTOR Button (hidden by default; shown after successful run with visualizer)
		this.inspectorButton = $('<a id="button-open-inspector" class="btn-pl-add" target="_blank" style="display:none;background:#e8832a;color:#fff;text-decoration:none"><i class="fa fa-map"></i> ' + gettext('Open Visualizer') + '</a>');
		this.html.append(this.inspectorButton);

		this.runButton.click(function(){

            // Los números de las conexiones son de la ejecución anterior
            if (window.EtlRowCounts) {
                window.EtlRowCounts.clear();
            }
            if (typeof window.setEtlRunStatusDock === 'function') {
                window.setEtlRunStatusDock({
                    status: 'Running',
                    message: gettext('Running'),
                    progress: 5
                });
            }

			var writer = new draw2d.io.json.Writer();

			writer.marshal(view, function(json){

				jsonCanvas = JSON.stringify(json)

				// FormData propio por ejecución: el global se reutiliza y acumula campos.
				var runData = new FormData();
				runData.append('jsonCanvas', jsonCanvas);
				runData.append('username', username);
				var etlId = ($('#etl_id').val() || '').trim();
				if (etlId) {
					// Liga el estado a este workspace; otras pestañas no lo verán.
					runData.append('id_ws', etlId);
				}

				$.ajax({
					type: 'POST',
					url: '/gvsigonline/etl/etl_read_canvas/',
					data: runData,
					beforeSend:function(xhr){
						xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
					},
					cache: false,
                    contentType: false,
                    processData: false,
					success: function (resp) {
						if (resp && resp.task_id) {
							window._etlCurrentTaskId = resp.task_id;
						}
						if (typeof getCurrentCanvasStatus === 'function') {
							getCurrentCanvasStatus();
						}
					},
					error: function () {
						if (typeof getCurrentCanvasStatus === 'function') {
							getCurrentCanvasStatus();
						}
					}
				});
			});
		});

		// Inject the DELETE Button
		this.deleteButton  = $('<button id="button-remove" class="btn-pl-add btn-pl-add--danger"><i class="fa fa-times"></i>' + gettext('Remove') + '</button>');
		this.html.append(this.deleteButton);
		this.deleteButton.click($.proxy(function(){
			if (typeof etlDeleteSelected === 'function') {
				if (etlDeleteSelected(this.view)) {
					this.disableButton(this.deleteButton, true);
				}
				return;
			}
			var node = this.view.getPrimarySelection();
			if (!node) {
				return;
			}
			var css = String((node && node.cssClass) || '');
			if (editablerestrictedly && (css.indexOf('input_') === 0 || css.indexOf('output_') === 0 || css === 'trans_ExecuteSQL')){
				return;
			}
			var command= new draw2d.command.CommandDelete(node);
			this.view.getCommandStack().execute(command);
			this.disableButton(this.deleteButton, true);
		},this));

		// Inject the UNDO Button and the callbacks
		this.undoButton  = $('<button id="button-undo" class="btn-pl-add btn-pl-add--outline"><i class="fa fa-reply"></i>' + gettext('Undo') + '</button>');
		this.html.append(this.undoButton);
		this.undoButton.click($.proxy(function(){
			   this.view.getCommandStack().undo();
		},this));

		// Inject the REDO Button and the callback
		this.redoButton  = $('<button id="button-redo" class="btn-pl-add btn-pl-add--outline"><i class="fa fa-share"></i>' + gettext('Redo') + '</button>');
		this.html.append(this.redoButton);
		this.redoButton.click($.proxy(function(){
		    this.view.getCommandStack().redo();
		},this));

		// Inject the ZOOM IN Button and the callbacks
		this.zoomInButton  = $('<button id="button-zoom-in" class="btn-pl-add btn-pl-add--outline"><i class="fa fa-search-plus"></i>'+gettext('Zoom In')+'</button>');
		this.html.append(this.zoomInButton);
		this.zoomInButton.button().click($.proxy(function(){
			this.disableButton(this.zoomOutButton, false);
			this.disableButton(this.resetButton, false);
		      this.view.setZoom(this.view.getZoom()*0.7,true);

		},this));

		// Inject the RESET ZOOM Button
		this.resetButton  = $('<button id="button-zoom-reset" class="btn-pl-add btn-pl-add--outline"><i class="fa fa-arrows-alt"></i> 1:1</button>');
		this.html.append(this.resetButton);
		this.resetButton.button().click($.proxy(function(){
			this.disableButton(this.zoomOutButton, true);
			this.disableButton(this.resetButton, true);
		    this.view.setZoom(1.0, true);

		},this));

		// Inject the ZOOM OUT Button and the callback
		this.zoomOutButton  = $('<button id="button-zoom-out" class="btn-pl-add btn-pl-add--outline"><i class="fa fa-search-minus"></i>'+gettext('Zoom Out')+'</button>');
		this.html.append(this.zoomOutButton);
		this.zoomOutButton.button().click($.proxy(function(){
			if(this.view.getZoom()<1 ){
				zoom=this.view.getZoom()*1.3
				if(zoom>1){
					this.view.setZoom(1, true);
					this.disableButton(this.zoomOutButton, true);
					this.disableButton(this.resetButton, true);
				}else{
					this.view.setZoom(zoom, true);
				}

			}

		},this));

        this.disableButton(this.undoButton, true);
        this.disableButton(this.redoButton, true);
		this.disableButton(this.deleteButton, true);
		this.disableButton(this.runButton, true);
		this.disableButton(this.zoomOutButton, true);
		this.disableButton(this.resetButton, true);
		this.disableButton(this.saveButton, true);
		this.disableButton(this.emptyButton, true);

		/*Draw Nodes if a workspace is restored*/
		if (cnv != null){

			for(o=0 ;o < cnv.length;o++){

				if (cnv[o]['type'] != 'draw2d.Connection'){

					

					type = cnv[o]['type']
					if (type == 'input_Postgres'){
						type = 'input_Postgis'

					}
					x = cnv[o]['x']
					y = cnv[o]['y']

					id = cnv[o]['id']
					ports = cnv[o]['ports']

					text = cnv[o]['name']

					parameters = cnv[o]['entities'][0]['parameters']
					schema = cnv[o]['entities'][0]['schema']
					schemaold = cnv[o]['entities'][0]['schemaold']

					var figure = eval("new "+type+"();");

					figure.addEntity("id");

					// Restaurar título editable de la cajita (si el usuario lo renombró)
					if (text && typeof figure.setName === 'function') {
						figure.setName(text);
					}
					if (typeof etlAliasFromDocument === 'function' && etlAliasFromDocument(cnv[o])) {
						figure.etlAlias = etlAliasFromDocument(cnv[o]);
					}

					taskparameters = {"id": figure.id, "parameters": parameters, "schema": schema, "schema-old": schemaold}

					isAlreadyInCanvas(jsonParams, taskparameters, figure.id)

					// Procesa datos con IA: recrear N entradas / M salidas ANTES de remapear cables
					if (type === 'trans_AIAction' && typeof figure.syncPorts === 'function') {
						var p0 = (parameters && parameters[0]) ? parameters[0] : {};
						var restoredIn = parseInt(p0.inputs_count, 10) || 1;
						var restoredOut = parseInt(p0.outputs_count, 10) || 1;
						// Si faltan counts, inferir por puertos guardados
						if ((!p0.inputs_count || !p0.outputs_count) && Array.isArray(ports)) {
							var nInPorts = 0;
							var nOutPorts = 0;
							for (var pi = 0; pi < ports.length; pi++) {
								var pname = String((ports[pi] && ports[pi].name) || '');
								if (pname.indexOf('input') === 0) {
									nInPorts++;
								} else if (pname.indexOf('output') === 0) {
									nOutPorts++;
								}
							}
							if (!p0.inputs_count && nInPorts) {
								restoredIn = nInPorts;
							}
							if (!p0.outputs_count && nOutPorts) {
								restoredOut = nOutPorts;
							}
						}
						figure.syncPorts(restoredIn, restoredOut);
					}

					arrayPorts = [];
					for(j=0;j<listLabel.length;j++){
						if(listLabel[j][0]==figure.id){
							arrayPorts = (listLabel[j][1] || []).concat(listLabel[j][2] || []);
							break;
						};
					};

					idRestore.push([id, figure.id, ports, arrayPorts])

					// create a command for the undo/redo support
					var command = new draw2d.command.CommandAdd(view, figure, x, y);
					view.getCommandStack().execute(command);

					multiIn = 0

					if (parameters && parameters.length != 0){

					Object.keys(parameters[0]).forEach(function(key){

						try{
							// Esquemas / listas complejas no tienen input en el DOM: no tocarlas
							if (key === 'output_schema' || key === 'output_schemas' || key === 'input_schemas' || key === 'sqls') {
								return;
							}
							if (parameters[0][key]){

								if ($('#'+key+'-'+figure.id).is('select') && !key.includes('epsg') && !key.includes('option') ){
									if ( typeof schemaold !== 'undefined'){

										if (Array.isArray(schemaold[multiIn])){
											for (k = 0; k < schemaold[multiIn].length; k++){
												$('#'+key+'-'+figure.id).append('<option>'+schemaold[multiIn][k]+'</option>')
											};
										}
										else{
											for (k = 0; k < schemaold.length; k++){
												$('#'+key+'-'+figure.id).append('<option>'+schemaold[k]+'</option>')
											};
										}
								}
								};

								if(key.startsWith('get_')){

									key_ = key.replace('get_', '')

									for (k = 0; k < parameters[0][key].length; k++){

										if (Array.isArray(parameters[0][key][k])){

											$('#'+key_+'-'+figure.id).append('<option value ="'+parameters[0][key][k][0]+'">'+parameters[0][key][k][1]+'</option>')

										}else{
											$('#'+key_+'-'+figure.id).append('<option>'+parameters[0][key][k]+'</option>')
										}
									};
								}

								multiIn = multiIn + 1

								if($('input:radio[name="'+key+'-'+figure.id+'"]').is(':radio')){

									$('#'+parameters[0][key].toLowerCase()+'-'+figure.id).attr('checked', true)
									$('#'+parameters[0][key].toLowerCase()+'-'+figure.id).val(parameters[0][key])

								}else if($('#'+key+'-'+figure.id).is(':checkbox')){

									$('#'+key+'-'+figure.id).attr('checked', true)
									$('#'+key+'-'+figure.id).val(parameters[0][key])

								}else{
									// Esquema, tabla y similares se cargan con un botón: si la opción guardada
									// no está en la lista, val() la ignora y el desplegable sale vacío
									if ($('#'+key+'-'+figure.id).is('select') && typeof etlEnsureOption === 'function'){
										[].concat(parameters[0][key]).forEach(function(value){
											etlEnsureOption($('#'+key+'-'+figure.id), value);
										});
									}
									$('#'+key+'-'+figure.id).val(parameters[0][key]);
								}
							
								if ( (type.startsWith('input_') || type.startsWith('output_') || type == 'trans_ExecuteSQL')  && editablerestrictedly){
									
									$('#'+key+'-'+figure.id).prop("disabled", true)
									$('input:radio[name="'+key+'-'+figure.id+'"]').prop("disabled", true)
									href = $("[href]")
									$('[id$="accept-'+figure.id+'"]').prop("disabled", true)

									Object.entries(href).forEach(function(entry){
										if ((entry[1].id).includes(figure.id)){
											$("#"+entry[1].id).addClass('disabled')
										}
									})
									
								}
							
							
							}

						} catch {
						}
					})
				}

				}else{
					s = false
					t = false

					for(j=0;j<idRestore.length;j++){
						if(cnv[o]['source']['node'] == idRestore[j][0]){
							cnv[o]['source']['node'] = idRestore[j][1]
							cnv[o]['source']['port'] = etlRemapRestoredPort(
								idRestore[j][2], idRestore[j][3], cnv[o]['source']['port']
							);
							s = true
						};

						if(cnv[o]['target']['node'] == idRestore[j][0]){
							cnv[o]['target']['node'] = idRestore[j][1]
							cnv[o]['target']['port'] = etlRemapRestoredPort(
								idRestore[j][2], idRestore[j][3], cnv[o]['target']['port']
							);
							t = true
						};

						if(s == true && t == true){
							break;
						};
					};

					var reader = new draw2d.io.json.Reader();
					reader.unmarshal(view, [cnv[o]]);

				};
			};
		};
    },

	/**
	 * @method
	 * Called if the selection in the cnavas has been changed. You must register this
	 * class on the canvas to receive this event.
	 *
	 * @param {draw2d.Canvas} emitter
	 * @param {Object} event
	 * @param {draw2d.Figure} event.figure
	 */
	onSelectionChanged : function(event)
	{
		this.disableButton(this.deleteButton,event.figure===null);
	},

	/**
	 * @method
	 * Sent when an event occurs on the command stack. draw2d.command.CommandStackEvent.getDetail()
	 * can be used to identify the type of event which has occurred.
	 *
	 * @template
	 *
	 * @param {draw2d.command.CommandStackEvent} event
	 **/
	stackChanged:function(event)
	{
        this.disableButton(this.undoButton, !event.getStack().canUndo());
		this.disableButton(this.redoButton, !event.getStack().canRedo());
		this.disableButton(this.runButton, false);
		this.disableButton(this.saveButton, false);
		this.disableButton(this.emptyButton, false);

	},

	disableButton:function(button, flag)
	{
	   button.prop("disabled", flag);
       if(flag){
            button.addClass("disabled");
        }
        else{
            button.removeClass("disabled");
        }
	}
});