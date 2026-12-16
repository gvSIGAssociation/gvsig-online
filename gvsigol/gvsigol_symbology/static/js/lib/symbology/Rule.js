/**
 * gvSIG Online.
 * Copyright (C) 2010-2017 SCOLAB.
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as
 * published by the Free Software Foundation, either version 3 of the
 * License, or (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU Affero General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with this program.  If not, see <http://www.gnu.org/licenses/>.
 */

/**
 * @author: Javier Rodrigo <jrodrigo@scolab.es>
 */
 
 
var Rule = function(id, name, title, options, utils) {
	this.id = id;
	this.name = name;
	this.title = title;
	this.abstract = "";
	this.filter = "";
	this.minscale = "";
	this.maxscale = "";
	this.order = 0;
	this.symbolizers = new Array();
	this.entries = new Array();
	this.label = null;
	this.utils = utils;
	this.selected = null;
	this.selectedCME = null;
	this.type = null;
	
	if (options) {
		this.id = options.id;
		this.name = options.name;
		this.title = options.title;
		this.abstract = "";
		this.filter = "";
		if(options.filter){
			this.filter = options.filter;
		}
		if(options.minscale && parseInt(options.minscale) >=0){
			this.minscale = parseInt(options.minscale);
		}
		if(options.maxscale && parseInt(options.maxscale) >=0){
			this.maxscale = parseInt(options.maxscale);
		}
		this.order = parseInt(options.order);
	}
	
};

Rule.prototype.getTableUI = function(allowImport, type, editableRule) {

	var self = this;
	var ui = '';
	this.type = type;
	editableRule = ( editableRule !== false ) || false;
	
	ui += '<div data-ruleid="' + this.id + '" class="col-md-12">';
	if(type == 'unique') {
		ui += 	'<div class="box">';
	} else {
		ui += 	'<div class="box collapsed-box">';
	}
	ui += 		'<div class="box-header with-border">';
	ui += 			'<div class="rule-preview" id="rule-preview-' + this.id + '"></div>';
	if(type == 'unique_values') {
		ui += 		'<i class="fa fa-bars unique-values-sort-handle gol-sym-sort-handle" title="' + gettext('Drag to reorder') + '" aria-hidden="true"></i>';
	}
	ui += 				'<h3 id="rule-title-' + this.id + '" class="box-title">' + symbologyEscapeHtml(this.title) + '</h3>';

		ui += 			'<div class="box-tools pull-right">';
	
	if(type != 'unique') {
		ui += 				'<button type="button" class="btn btn-box-tool btn-box-tool-custom" data-widget="collapse" title="' + gettext('Show or hide the rule') + '" aria-label="' + gettext('Show or hide the rule') + '">';
		ui += 					'<i class="fa fa-plus" aria-hidden="true"></i>';
		ui += 				'</button>';
	}
		ui += 				'<div class="btn-group">';
		if (editableRule) {
			ui += 					'<button type="button" data-toggle="dropdown" class="btn btn-box-tool btn-box-tool-custom dropdown-toggle" title="' + gettext('Rule options') + '" aria-label="' + gettext('Rule options') + '" aria-haspopup="true">';
			ui += 						'<i class="fa fa-wrench" aria-hidden="true"></i>';
			ui += 					'</button>';
			ui += 					'<ul class="dropdown-menu" role="menu">';
			ui += 						'<li><a href="#" id="edit-rule-' + this.id + '" data-ruleid="' + this.id + '"><i class="fa fa-edit m-r-5"></i> ' + gettext('Edit rule') + '</a></li>';
			if((type == 'expressions' || type == 'clusteredpoints') && !SymbologyUtils.isElseFilter(this.filter)) {
				ui += 					'<li><a href="#" class="create-expression" id="create-expression-' + this.id + '" data-ruleid="' + this.id + '"><i class="fa fa-filter m-r-5"></i> ' + gettext('Edit filter') + '</a></li>';
				
			}
			ui += 					'</ul>';
		}
		ui += 				'</div>';
	if(type != 'unique') {
		ui += 				'<button type="button" data-ruleid="' + this.id + '" class="btn btn-box-tool btn-box-tool-custom delete-rule" title="' + gettext('Delete') + '" aria-label="' + gettext('Delete') + '">';
		ui += 					'<i class="fa fa-times" aria-hidden="true"></i>';
		ui += 				'</button>';
	}
		ui += 			'</div>';
	
	ui += 			'</div>';
	ui += 			'<div class="box-body">';
	ui += 				'<div class="table-responsive">';
	ui += 					'<table id="rule-' + this.id + '-symbolizers" class="table no-margin">';
	ui += 						'<thead>';
	ui += 							'<tr>';
	ui += 								'<th></th>';
	ui += 								'<th>' + gettext('Preview') + '</th>';
	ui +=	 							'<th></th>';											
	ui += 							'</tr>';
	ui += 						'</thead>';
	ui += 						'<tbody id="table-symbolizers-body-' + this.id + '"></tbody>';
	ui += 					'</table>';
	ui += 				'</div>';
	ui += 			'</div>';
	ui += 			'<div class="box-footer clearfix">';
	ui += 				'<a id="append-symbol-button-' + this.id + '" href="javascript:void(0)" class="btn btn-sm btn-default btn-flat pull-right margin-r-5"><i class="fa fa-star-o margin-r-5"></i>' + gettext('Append symbolizer') + '</a>';
	if (type != 'clusteredpoints' && typeof SymbolPresets !== 'undefined' && this.utils && this.utils.getFeatureType
			&& SymbolPresets.forType(this.utils.getFeatureType()).length) {
		ui += 			'<a id="preset-symbol-button-' + this.id + '" href="javascript:void(0)" class="btn btn-sm btn-default btn-flat pull-right margin-r-5"><i class="fa fa-th-large margin-r-5"></i>' + symoptT('Presets') + '</a>';
	}
	if(type == 'clusteredpoints' || type == 'expressions') {
		ui += 				'<a id="append-textsymbol-button-' + this.id + '" href="javascript:void(0)" class="btn btn-sm btn-default btn-flat pull-right margin-r-5"><i class="fa fa-font margin-r-5"></i>' + gettext('Append textsymbolizer') + '</a>';
	}
	if (allowImport){
		ui += 			'<a id="import-symbol-button-' + this.id + '" href="" class="btn btn-sm btn-default btn-flat pull-right margin-r-5"><i class="fa fa-download margin-r-5"></i>' + gettext('Import from library') + '</a>';
	}
	ui += 			'</div>';
	ui += 		'</div>';
	ui += 	'</div>';
	ui += '</div>';
	
	return ui;
};

Rule.prototype.getColorMapEntryUI = function() {
	var self = this;
	
	var ui = '';
	
	ui += '<div data-ruleid="' + this.id + '" class="col-md-12">';
	ui += 	'<div class="box">';
	ui += 		'<div class="box-header with-border">';
	ui += 			'<div class="rule-preview" id="rule-preview-' + this.id + '"></div>';
	ui += 				'<h3 id="rule-title-' + this.id + '" class="box-title">' + symbologyEscapeHtml(this.title) + '</h3>';
	ui += 				'<div class="box-tools pull-right">';
	ui += 					'<button type="button" data-ruleid="' + this.id + '" class="btn btn-box-tool btn-box-tool-custom delete-rule" title="' + gettext('Delete') + '" aria-label="' + gettext('Delete') + '">';
	ui += 						'<i class="fa fa-times" aria-hidden="true"></i>';
	ui += 					'</button>';
	ui += 				'</div>';
	ui += 			'</div>';
	ui += 			'<div class="box-body">';
	ui += 				'<div class="table-responsive">';
	ui += 					'<table id="rule-' + this.id + '-symbolizers" class="table no-margin">';
	ui += 						'<thead>';
	ui += 							'<tr>';
	ui += 								'<th></th>';
	ui += 								'<th>' + gettext('Color') + '</th>';
	ui += 								'<th>' + gettext('Quantity') + '</th>';
	ui += 								'<th>' + gettext('Label') + '</th>';
	ui += 								'<th>' + gettext('Opacity') + '</th>';
	ui +=	 							'<th></th>';											
	ui += 							'</tr>';
	ui += 						'</thead>';
	ui += 						'<tbody id="table-entries-body-' + this.id + '"></tbody>';
	ui += 					'</table>';
	ui += 				'</div>';
	ui += 			'</div>';
//	ui += 			'<div class="box-footer clearfix">';
//	ui += 				'<a id="append-color-entry-button-' + this.id + '" href="javascript:void(0)" class="btn btn-sm btn-default btn-flat pull-right margin-r-5"><i class="fa fa-tint margin-r-5"></i>' + gettext('Append color map entry') + '</a>';
//	ui += 			'</div>';
	ui += 		'</div>';
	ui += 	'</div>';
	ui += '</div>';
	
	return ui;
};

Rule.prototype.registerEvents = function(type) {
	var self = this;
	
	$("#edit-rule-" + this.id).on('click', function(e){
		var ui = '';
		ui += '<div class="box">';
		ui += 	'<div class="box-body">';
		ui += 		'<div class="row">';
		ui += 			'<div class="col-md-12 form-group">';
		ui += 				'<label>' + gettext('Rule name') + '</label>';
		ui += 				'<input id="r-name-' + self.id + '" type="text" value="' + symbologyEscapeHtml(self.name) + '" class="form-control">';
		ui += 			'</div>';
		ui += 			'<div class="col-md-12 form-group">';
		ui += 				'<label>' + gettext('Rule title') + '</label>';
		ui += 				'<input id="r-title-' + self.id + '" type="text" value="' + symbologyEscapeHtml(self.title) + '" class="form-control">';
		ui += 			'</div>';
		ui += 		'</div>';
		
		// Mínimo y máximo solo en las clases de intervalo (no en la de «sin valor»)
		var isRange = type == "intervals" && !(self.filter && self.filter.operation === 'is_null');
		if(isRange){
			ui += 	'<div class="row">';
			ui += 		'<div class="col-md-12 form-group">';
			ui += 			'<label>' + gettext( 'Minimum interval') + '</label>';
			ui += 			'<input placeholder="' + gettext('Minimum interval') + '" name="minvalue" id="minvalue-' + self.id + '" type="number" step="any" value="'+self.filter['value1']+'" class="form-control">';					
			ui += 		'</div>';
			ui += 	'</div>';
			ui += 	'<div class="row">';
			ui += 		'<div class="col-md-12 form-group">';
			ui += 			'<label>' + gettext( 'Maximum interval') + '</label>';
			ui += 			'<input placeholder="' + gettext('Maximum interval') + '" name="r-maxscale" id="maxvalue-' + self.id + '" type="number" step="any" value="'+self.filter['value2']+'" class="form-control">';					
			ui += 		'</div>';
			ui += 	'</div>';
		}
		
		if(type == undefined || type != "unique"){
			ui += 	'<div class="row">';
			ui += 		'<div class="col-md-12 form-group">';
			ui += 			'<input id="has-custom-scale-denominator" type="checkbox" class="has-custom-scale-denominator" data-orig="'+self.id+'">   ' + gettext('Define custom scale denominators?') + '</input>';
			ui += 		'</div>';
			ui += 	'</div>';
			ui += 	'<div class="row">';
			ui += 		'<div class="col-md-12 form-group">';
			ui += 			'<label>' + gettext( 'Minimum scale denominator') + '</label>';
			ui += 			'<input placeholder="' + gettext('No limit') + '" name="r-minscale" id="r-minscale-' + self.id + '" type="number" step="any" value="'+self.minscale+'" class="form-control">';					
			ui += 		'</div>';
			ui += 	'</div>';
			ui += 	'<div class="row">';
			ui += 		'<div class="col-md-12 form-group">';
			ui += 			'<label>' + gettext( 'Maximum scale denominator') + '</label>';
			ui += 			'<input placeholder="' + gettext('No limit') + '" name="r-maxscale" id="r-maxscale-' + self.id + '" type="number" step="any" value="'+self.maxscale+'" class="form-control">';					
			ui += 		'</div>';
		}
		ui += 	'<div class="box-footer clearfix">';
		ui += 		'<button id="save-rule-metadata-' + self.id + '" class="btn btn-sm btn-success btn-flat pull-right margin-r-5">';
		ui += 			'<i class="fa fa-floppy-o margin-r-5"></i>' + gettext('Save');
		ui += 		'</button>';
		ui += 	'</div>';
		
		ui += 	'</div>';
		ui += '</div>';
		
		$('#modal-edit-rule-content').empty();
		$('#modal-edit-rule-content').append(ui);
		
		$("#save-rule-metadata-" + self.id).on('click', function(e){
			var name = $("#r-name-" + self.id).val();
			var title = $("#r-title-" + self.id).val();
			// Escala propia de la regla si se marca la casilla; si no, la del estilo. Antes se
			// copiaba siempre la del estilo y los campos de la regla no servían de nada.
			var custom = $(".has-custom-scale-denominator[data-orig=" + self.id + "]").is(':checked');
			var minscale = custom ? $("#r-minscale-" + self.id).val() : $("#symbol-minscale").val();
			var maxscale = custom ? $("#r-maxscale-" + self.id).val() : $("#symbol-maxscale").val();
			
			if(isRange){
				var minvalue = $("#minvalue-" + self.id).val();
				var maxvalue = $("#maxvalue-" + self.id).val();
				self.filter['value1'] = minvalue;
				self.filter['value2'] = maxvalue;
			}
			
			self.name = name;
			self.title = title;
			self.minscale = minscale;
			self.maxscale = maxscale;
			
			$('#rule-title-' + self.id).text(title);
			
			$('#modal-edit-rule').modal('hide');
		});
		
		$('#modal-edit-rule').modal('show');
		
		var style_minscale = $("#symbol-minscale").val();
		var style_maxscale = $("#symbol-maxscale").val();
		// -1, vacío y null son «sin límite» (antes -1 frente a "" marcaba la casilla sin motivo)
		var normScale = function(v) {
			var n = parseFloat(v);
			return (isNaN(n) || n < 0) ? '' : String(n);
		};
		$("#r-minscale-" + self.id).val(normScale(self.minscale));
		$("#r-maxscale-" + self.id).val(normScale(self.maxscale));
		if(normScale(self.minscale) != normScale(style_minscale) || normScale(self.maxscale) != normScale(style_maxscale)){
			var id = self.id;
			$(".has-custom-scale-denominator[data-orig="+id+"]").prop('checked', true);
		}else{
			var id = self.id;
			$("#r-minscale-"+id).prop("disabled",true);
		    $("#r-maxscale-"+id).prop("disabled",true);
		}
		
		$(".has-custom-scale-denominator").on('click', function(e){	
			var id = $(this).attr("data-orig");
			var ckeck =  $(this).is(':checked');
			if(!ckeck){
				$("#r-minscale-"+id).val($("#symbol-minscale").val());
				$("#r-maxscale-"+id).val($("#symbol-maxscale").val());
			}
			$("#r-minscale-"+id).prop("disabled",!ckeck);
		    $("#r-maxscale-"+id).prop("disabled",!ckeck);
		});
	});
	
	$("#append-symbol-button-" + this.id).on('click', function(e){
		self.addSymbolizer();
	});

	$("#preset-symbol-button-" + this.id).on('click', function(e){
		e.preventDefault();
		SymbolPresets.open(self);
	});
	
	$("#append-textsymbol-button-" + this.id).on('click', function(e){
		e.preventDefault();
		if (self.type == 'clusteredpoints') {
			var textsymbolizer = self.addTextSymbolizer();
			textsymbolizer.fill = "#ffffff";
			textsymbolizer.label = "count";
			textsymbolizer.is_actived = true;
			textsymbolizer.AnchorPointX = 0.5;
			textsymbolizer.AnchorPointY = 0.8;
			return;
		}
		var textsymbolizer = self.addTextSymbolizer({is_actived: true});
		self.placeSymbolizerFirst(textsymbolizer);
		self.setSelected(textsymbolizer);
		self.updateForm();
		self.preview();
		$('#modal-symbolizer').modal('show');
	});
	
	$("#append-color-entry-button-" + this.id).on('click', function(e){
		self.addColorMapEntry();
	});
	
	$("#import-symbol-button-" + this.id).on('click', function(e){
		e.preventDefault();
		$('#modal-import-symbol').modal('show');
		
		$(".users-list").empty();
		var libraryId = $("#select-library").val();
		if (libraryId) {
			self.getSymbolsFromLibrary(libraryId);
		}
		
		$("#select-library").on('change', function(e) {
			$(".users-list").empty();
			self.getSymbolsFromLibrary(this.value);
		});
	});
	
};

Rule.prototype.registerCMEEvents = function() {
	var self = this;
	
	$("#append-color-entry-button-" + this.id).on('click', function(e){
		self.addColorMapEntry();
	});
	
};

Rule.prototype.externalGraphicPreview = function(baseUrl) {
	var maxSize = 0;
	for (var i = 0; i < this.symbolizers.length; i++) {
		if (this.symbolizers[i].type !== 'ExternalGraphicSymbolizer') {
			continue;
		}
		var n = parseInt(this.symbolizers[i].size, 10);
		if (n > maxSize) {
			maxSize = n;
		}
	}
	if (!maxSize || !baseUrl) {
		return null;
	}
	var url = baseUrl
		.replace(/([?&])(?:WIDTH|HEIGHT)=[^&]*/gi, '')
		.replace(/&&+/g, '&')
		.replace(/\?&/g, '?')
		.replace(/[?&]$/, '');
	var dpi = 192;
	if (/LEGEND_OPTIONS=/i.test(url)) {
		url = url.replace(/LEGEND_OPTIONS=([^&]*)/i, function(_, value) {
			var text = value;
			try { text = decodeURIComponent(value); } catch (e) { text = value; }
			var parts = text.split(';').filter(function(part) {
				return part && !/^dpi:/i.test(part) && !/^forceLabels:/i.test(part);
			});
			parts.push('forceLabels:off');
			parts.push('dpi:' + dpi);
			return 'LEGEND_OPTIONS=' + parts.join(';');
		});
	} else {
		url += (url.indexOf('?') >= 0 ? '&' : '?') + 'LEGEND_OPTIONS=forceLabels:off;dpi:' + dpi;
	}
	return {
		url: url,
		displayPx: Math.min(Math.max(maxSize, 16), 48)
	};
};

Rule.prototype.preview = function() {
	this.symbolizers.sort(function(a, b){
		return parseInt(b.order) - parseInt(a.order);
	});
	
	var url;
	var displayPx = 0;
	var graphicPreview = this.externalGraphicPreview(this.utils.getPreviewUrl());
	if (typeof SymbolOptions !== 'undefined' && SymbolOptions.anyAdvanced(this.symbolizers)) {
		// con simbología avanzada la vista previa la genera el servidor con el SLD que se publica
		url = SymbolOptions.previewUrl(this.utils.getPreviewUrl(), this.symbolizers);
	} else if (graphicPreview) {
		var sldBody = this.utils.getSLDBody(this.symbolizers);
		url = graphicPreview.url + '&SLD_BODY=' + encodeURIComponent(sldBody);
		displayPx = graphicPreview.displayPx;
	} else {
		var sldBody = this.utils.getSLDBody(this.symbolizers);
		url = this.utils.getPreviewUrl() + '&SLD_BODY=' + encodeURIComponent(sldBody);
	}
	var style = displayPx ? ' style="height:' + displayPx + 'px;width:auto;"' : '';
	var ui = '<img id="rule-preview-img" src="' + url + '" class="rule-preview"' + style + '></img>';
	$("#rule-preview-" + this.id).empty();
	$("#rule-preview-" + this.id).append(ui);
};

Rule.prototype.previewRaster = function() {
	var ui = '<img id="rule-preview-img" src="' + IMG_PATH + 'raster.png" class="rule-preview"></img>';
		
	$("#rule-preview-" + this.id).empty();
	$("#rule-preview-" + this.id).append(ui);
};

Rule.prototype.libraryPreview = function(rid,json_symbolizers) {
	var symbolizers = new Array();
	for (var i=0; i<json_symbolizers.length; i++) {
		var json = JSON.parse(json_symbolizers[i].json);
		var type = json_symbolizers[i].type;
		var options = json[0].fields;
		var symbolizer = null;
		if (type == 'MarkSymbolizer') {
			symbolizer = new MarkSymbolizer(this.rule, options, this.utils);
			
		} else if (type == 'LineSymbolizer') {
			symbolizer = new LineSymbolizer(this.rule, options, this.utils);
			
		} else if (type == 'PolygonSymbolizer') {
			symbolizer = new PolygonSymbolizer(this.rule, options, this.utils);
			
		}
		symbolizers.push(symbolizer);
	}
	symbolizers.sort(function(a, b){
		return parseInt(b.order) - parseInt(a.order);
	});
	
	var url;
	var cls = 'rule-preview';
	if (typeof SymbolOptions !== 'undefined' && SymbolOptions.anyAdvanced(symbolizers)) {
		// diálogo «Importar desde librería»: símbolos avanzados al tamaño de la tarjeta (a 20 px no se
		// distinguen las marcas, flechas ni tramas)
		var size = this.utils.getFeatureType() == 'LineSymbolizer' ? [110, 48] : [48, 48];
		url = SymbolOptions.previewUrl(this.utils.getPreviewUrl(), symbolizers, size[0], size[1]);
		cls += ' gol-sym-preview-large';
	} else {
		var sldBody = this.utils.getSLDBody(symbolizers);
		url = this.utils.getPreviewUrl() + '&SLD_BODY=' + encodeURIComponent(sldBody);
	}
	var ui = '<img id="rule-preview-img" src="' + url + '" class="' + cls + '"></img>';
	$("#library-symbol-preview-div-" + rid).empty();
	$("#library-symbol-preview-div-" + rid).append(ui);
};


Rule.prototype.getSymbolsFromLibrary = function(libraryId) {
	var self = this;
	$.ajax({
		type: "POST",
		async: false,
		url: "/gvsigonline/symbology/get_symbols_from_library/",
		beforeSend:function(xhr){
			xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
		},
		data: {
			library_id: libraryId
		},
		success: function(response){
			var symbols = response.rules;
			
			for (var i=0; i<symbols.length; i++) {
				
				var symbol = symbols[i];
				
				var symbolizers = symbol.symbolizers;
				
				var symbolView = '';	
				symbolizers.sort(function(a, b) {
				    return a.order - b.order;
				});
				symbolizers.reverse();
				if (symbolizers && symbolizers.length > 0){
					if(symbolizers[0].type == 'ExternalGraphicSymbolizer') {
						var graphic = JSON.parse(symbolizers[0].json);
						symbolView += '<li>';
						symbolView += 	'<img style="height: ' + symbologyEscapeHtml(graphic[0].fields.size) + 'px; width: auto;" src="' + symbologyEscapeHtml(graphic[0].fields.online_resource) + '" class="preview-eg"></img>';
						symbolView += 	'<a class="users-list-name" data-rid="' + response.rules[i].id + '" href="">' + symbologyEscapeHtml(response.rules[i].title) + '</a>';
						symbolView += '</li>';
						$(".users-list").append(symbolView);
						
					} else {
						symbolView += '<li>';
						symbolView += 	'<div id="library-symbol-preview-div-' + response.rules[i].id + '"></div>';
						symbolView += 	'<a class="users-list-name" data-rid="' + response.rules[i].id + '" href="">' + symbologyEscapeHtml(response.rules[i].title) + '</a>';
						symbolView += '</li>';
						$(".users-list").append(symbolView);
						self.libraryPreview(symbol.id, symbolizers);
					}
				
					$(".users-list-name").on('click', function(e){
						e.preventDefault();
						for (var j=0; j<symbols.length; j++) {
							if (symbols[j].id == this.dataset.rid) {
								if (symbols[j].symbolizers[0].type == self.utils.getFeatureType() || 
									(symbols[j].symbolizers[0].type == 'ExternalGraphicSymbolizer' && self.utils.getFeatureType() == 'PointSymbolizer') || 
										(symbols[j].symbolizers[0].type == 'MarkSymbolizer' && self.utils.getFeatureType() == 'PointSymbolizer')) {
									
									self.loadLibrarySymbol(symbols[j].symbolizers);
									
								} else {
									messageBox.show('warning', gettext('Selected symbol is not compatible with the layer'));
									
								}						
							}
						}	
						$('#modal-import-symbol').modal('hide');
					});
				}
			}
		},
	    error: function(){}
	});
};


Rule.prototype.loadLibrarySymbol = function(symbolizers) {
	var self = this;
	var texts = [];
	for (var t = 0; t < this.symbolizers.length; t++) {
		if (this.symbolizers[t].type == 'TextSymbolizer') {
			texts.push(this.symbolizers[t]);
		}
	}
	$("#table-symbolizers-body-" + this.id).empty();
	this.symbolizers = [];
	
	symbolizers.sort(function(a, b) {
	    return a.order - b.order;
	});
	try {
		for (var i=0; i<symbolizers.length; i++) {
			
			var symbolizer = JSON.parse(symbolizers[i].json);
			var order = symbolizers[i].order;
			var options = symbolizer[0].fields;
			options['order'] = order;
			
			if (symbolizer[0].model == 'gvsigol_symbology.externalgraphicsymbolizer') {
				this.addExternalGraphicSymbolizer(options);
				
			} else if (symbolizer[0].model == 'gvsigol_symbology.textsymbolizer') {
				continue;
			} else {
				this.addSymbolizer(options);
			}	
			
		}
	} finally {
		for (var k = 0; k < texts.length; k++) {
			var text = texts[k];
			var row = $(text.getTableUI());
			$('#rule-' + this.id + '-symbolizers tbody').append(row);
			row.find('.edit-label-link-' + text.id).on('click', function(e){
				e.preventDefault();
				self.setSelected(self.getSymbolizerById($(this).attr("data-labelid")));
				self.updateForm();
				$('#modal-symbolizer').modal('show');
			});
			row.find('.delete-label-link-' + text.id).on('click', function(e){
				e.preventDefault();
				self.removeSymbolizer($(this).attr("data-labelid"));
			});
			this.symbolizers.push(text);
			if (typeof text.updatePreview === 'function') {
				text.updatePreview();
			}
		}
		this.preview();
	}
};

/**
 * Sustituye los simbolizadores de la regla por los de un símbolo predefinido (SymbolPresets.js).
 * La etiqueta se conserva. Las filas quedan como al cargar un estilo: la de arriba es order 0.
 */
Rule.prototype.applyPreset = function(preset) {
	$("#table-symbolizers-body-" + this.id).empty();
	this.removeAllSymbolizers();
	var defs = SymbolPresets.definitions(preset);
	defs.sort(function(a, b) {
		return a.order - b.order;
	});
	for (var i = 0; i < defs.length; i++) {
		this.addSymbolizer(defs[i]);
	}
	this.preview();
};

Rule.prototype.addSymbolizer = function(options) {
	var self = this;
	
	var symbolizer = null;
	if (this.utils.getFeatureType() == 'PointSymbolizer') {
		symbolizer = new MarkSymbolizer(this, options, this.utils);
		
	} else if (this.utils.getFeatureType() == 'LineSymbolizer') {
		symbolizer = new LineSymbolizer(this, options, this.utils);
		
	} else if (this.utils.getFeatureType() == 'PolygonSymbolizer') {
		symbolizer = new PolygonSymbolizer(this, options, this.utils);
	}
	
	if (!symbolizer) {
		console.warn('Cannot create symbolizer: unknown feature type "' + this.utils.getFeatureType() + '"');
		return null;
	}
	
	$('#rule-' + this.id + '-symbolizers tbody').append(symbolizer.getTableUI());
	
	$('#rule-' + this.id + '-symbolizers tbody').sortable({
		placeholder: "sort-highlight",
		handle: ".handle",
		forcePlaceholderSize: true,
		zIndex: 999999
	});
	
	$('#rule-' + this.id + '-symbolizers tbody').on("sortupdate", function(event, ui){			
		var rows = ui.item[0].parentNode.children;
		for(var i=0; i < rows.length; i++) {
			var symbol = self.getSymbolizerById(rows[i].dataset.rowid);
			if (symbol) {
				symbol.order = i;
			}
		}
		self.preview();
	});
	
	$(".edit-symbolizer-link-" + this.id).on('click', function(e){	
		e.preventDefault();
		self.setSelected(self.getSymbolizerById(this.dataset.symbolizerid));
		self.updateForm();
		$('#modal-symbolizer').modal('show');
	});
	
	$(".delete-symbolizer-link-" + this.id).on('click', function(e){	
		e.preventDefault();
		self.removeSymbolizer(this.dataset.symbolizerid);
	});
	
	this.symbolizers.push(symbolizer);
	symbolizer.updatePreview();
	this.preview();
	
	return symbolizer;
};

Rule.prototype.addTextSymbolizer = function(options) {
	var self = this;
	var symbolizer = new TextSymbolizer(this, "",  options, this.utils);
		
	$('#rule-' + this.id + '-symbolizers tbody').append(symbolizer.getTableUI());
	
	$('#rule-' + this.id + '-symbolizers tbody').sortable({
		placeholder: "sort-highlight",
		handle: ".handle",
		forcePlaceholderSize: true,
		zIndex: 999999
	});
	
	$('#rule-' + symbolizer.id + '-symbolizers tbody').on("sortupdate", function(event, ui){			
		var rows = ui.item[0].parentNode.children;
		for(var i=0; i < rows.length; i++) {
			var symbol = self.getSymbolizerById(rows[i].dataset.rowid);
			if (symbol) {
				symbol.order = i;
			}
		}
		self.preview();
	});
	
	$(".edit-label-link-" + symbolizer.id).on('click', function(e){	
		e.preventDefault();
		self.setSelected(self.getSymbolizerById($(this).attr("data-labelid")));
		self.updateForm();
		$('#modal-symbolizer').modal('show');
	});
	
	$(".delete-label-link-" + symbolizer.id).on('click', function(e){	
		e.preventDefault();
		self.removeSymbolizer($(this).attr("data-labelid"));
	});
	
	this.symbolizers.push(symbolizer);
	symbolizer.updatePreview();
	this.preview();
	
	return symbolizer;
};

Rule.prototype.addExternalGraphicSymbolizer = function(options) {
	var self = this;
	
	var symbolizer = new ExternalGraphicSymbolizer(options.name, options.format, options.size, options.online_resource);
	symbolizer.rule = this;
	var uuid = (this.utils && typeof this.utils.generateUUID === 'function') ? this.utils.generateUUID() : String(new Date().getTime());
	symbolizer.id = 'externalgraphic' + uuid;
	if (options && options.order !== undefined && options.order !== null && options.order !== '') {
		symbolizer.order = options.order;
	}
	if (options && options.opacity !== undefined && options.opacity !== null && options.opacity !== '') {
		symbolizer.opacity = options.opacity;
	}
	if (options && options.rotation !== undefined && options.rotation !== null && options.rotation !== '') {
		symbolizer.rotation = options.rotation;
	}
	
	var row = $(symbolizer.getTableUI());
	$('#rule-' + this.id + '-symbolizers tbody').append(row);	
	$('#rule-' + this.id + '-symbolizers tbody').sortable({
		placeholder: "sort-highlight",
		handle: ".handle",
		forcePlaceholderSize: true,
		zIndex: 999999
	});
	$('#rule-' + this.id + '-symbolizers tbody').on("sortupdate", function(event, ui){});
	
	row.find('.edit-eg-link').on('click', function(e){	
		e.preventDefault();
		self.setSelected(self.getSymbolizerById(this.dataset.symbolizerid));
		self.updateForm();
		$('#modal-symbolizer').modal('show');
	});
	row.find('.delete-symbolizer-link-' + this.id).on('click', function(e){	
		e.preventDefault();
		self.removeSymbolizer(this.dataset.symbolizerid);
	});
	
	this.symbolizers.push(symbolizer);
};

Rule.prototype.addColorMapEntry = function(options) {
	var self = this;
	
	var colorMapEntry = new ColorMapEntry(this, options, this.utils);
	
	$('#rule-' + this.id + '-symbolizers tbody').append(colorMapEntry.getTableUI());
	
	$('#rule-' + this.id + '-symbolizers tbody').sortable({
		placeholder: "sort-highlight",
		handle: ".handle",
		forcePlaceholderSize: true,
		zIndex: 999999
	});
	
	$('#rule-' + this.id + '-symbolizers tbody').on("sortupdate", function(event, ui){			
		var rows = ui.item[0].parentNode.children;
		for(var i=0; i < rows.length; i++) {
			var cme = self.getCMEById(rows[i].dataset.rowid);
			if (cme) {
				cme.order = i;
			}
		}
	});
	
	$(".edit-color-map-entry-link-" + this.id).on('click', function(e){	
		e.preventDefault();
		self.setSelectedCME(self.getCMEById(this.dataset.colormapentryid));
		self.updateCMEForm();
		$('#modal-color-map-entry').modal('show');
	});
	$(".delete-color-map-entry-link-" + this.id).one('click', function(e){	
		e.preventDefault();
		self.removeColorMapEntry(this.dataset.colormapentryid);
	});
	
	colorMapEntry.updatePreview();
	this.entries.push(colorMapEntry);
};

Rule.prototype.setLabel = function(label) {
	this.label = label;
};

Rule.prototype.getLabel = function() {
	return this.label;
};

Rule.prototype.setSelected = function(symbolizer) {
	this.selected = symbolizer;
};

Rule.prototype.setSelectedCME = function(cme) {
	this.selectedCME = cme;
};

Rule.prototype.updateForm = function() {
	if (typeof SymbolOptions !== 'undefined') {
		SymbolOptions.cleanup(); // lo que añade el editor de simbología avanzada (vista previa, eventos)
	}
	$('#tab-menu').empty();
	$('#tab-content').empty();	
	
	if (this.selected.type == 'MarkSymbolizer') {
		$('#tab-menu').append(this.selected.getTabMenu());
		$('#tab-content').append(this.selected.getGraphicTabUI());
		$('#tab-content').append(this.selected.getFillTabUI());
		$('#tab-content').append(this.selected.getStrokeTabUI());
		$('#tab-content').append(this.selected.getRotationTabUI());		
		$('.nav-tabs a[href="#graphic-tab"]').tab('show');
		this.selected.registerEvents();
		
	} else if (this.selected.type == 'ExternalGraphicSymbolizer') {
		$('#tab-menu').append(this.selected.getTabMenu());
		$('#tab-content').append(this.selected.getSizeTabUI());
		$('.nav-tabs a[href="#eg-size-tab"]').tab('show');
		this.selected.registerEvents();
		
	} else if (this.selected.type == 'LineSymbolizer') {
		$('#tab-menu').append(this.selected.getTabMenu());
		$('#tab-content').append(this.selected.getStrokeTabUI());
		$('.nav-tabs a[href="#stroke-tab"]').tab('show');
		this.selected.registerEvents();
		
	} else if (this.selected.type == 'PolygonSymbolizer') {
		$('#tab-menu').append(this.selected.getTabMenu());
		$('#tab-content').append(this.selected.getFillTabUI());
		$('#tab-content').append(this.selected.getStrokeTabUI());
		$('.nav-tabs a[href="#fill-tab"]').tab('show');
		this.selected.registerEvents();
		
	} else if (this.selected.type == 'TextSymbolizer') {
		var embedded = this.type == "clusteredpoints" || this.type == "expressions";
		$('#tab-menu').append(this.selected.getTabMenu(embedded));
		$('#tab-content').append(this.selected.getFontTabUI(this.type=="clusteredpoints"));
		$('#tab-content').append(this.selected.getHaloTabUI());
		
		$('.nav-tabs a[href="#label-font-tab"]').tab('show');
		this.selected.registerEvents();
	}
};

Rule.prototype.updateCMEForm = function() {
	$('#tab-menu').empty();
	$('#tab-content').empty();	
	
	$('#tab-menu').append(this.selectedCME.getTabMenu());
	$('#tab-content').append(this.selectedCME.getColorMapEntryTabUI());

	this.selectedCME.registerEvents();
};

Rule.prototype.getNextSymbolizerId = function() {
	return this.symbolizers.length;
};

Rule.prototype.getSymbolizers = function() {
	return this.symbolizers;
};

Rule.prototype.getEntries = function() {
	return this.entries;
};


Rule.prototype.getSymbolizerById = function(id) {
	for (var i=0; i < this.symbolizers.length; i++) {
		if (this.symbolizers[i].id == id) {
			return this.symbolizers[i];
		}
	}
};

Rule.prototype.getCMEById = function(id) {
	for (var i=0; i < this.entries.length; i++) {
		if (this.entries[i].id == id) {
			return this.entries[i];
		}
	}
};

Rule.prototype.removeSymbolizer = function(id) {
	for (var i=0; i < this.symbolizers.length; i++) {
		if (this.symbolizers[i].id == id) {
			this.symbolizers.splice(i, 1);
			break;
		}
	}
	var tbody = document.getElementById('table-symbolizers-body-' + this.id);
	if (tbody) {
		for (var i=0; i<tbody.children.length; i++) {
			if(tbody.children[i].dataset.rowid == id) {
				tbody.removeChild(tbody.children[i]);
				break;
			}
		}
	}
	this.preview();
};

Rule.prototype.removeColorMapEntry = function(id) {
	for (var i=0; i < this.entries.length; i++) {
		if (this.entries[i].id == id) {
			this.entries.splice(i, 1);
		}
	}
	var tbody = document.getElementById('table-entries-body-' + this.id);
	for (var i=0; i<tbody.children.length; i++) {
		if(tbody.children[i].dataset.rowid == id) {
			tbody.removeChild(tbody.children[i]);
		}
	}
};

Rule.prototype.removeAllSymbolizers = function(id) {
	this.symbolizers.splice(0, this.symbolizers.length);
	this.preview();
};

Rule.prototype.removeAllEntries = function(id) {
	this.entries.splice(0, this.entries.length);
};

Rule.prototype.removeLabel = function() {
	this.label = null;
};

Rule.prototype.placeSymbolizerFirst = function(symbolizer) {
	var tbody = $('#rule-' + this.id + '-symbolizers tbody');
	var row = tbody.find('tr[data-rowid="' + symbolizer.id + '"]');
	if (row.length) {
		tbody.prepend(row);
	}
	var rows = tbody.children();
	for (var i = 0; i < rows.length; i++) {
		var symbol = this.getSymbolizerById(rows[i].dataset.rowid);
		if (symbol) {
			symbol.order = i;
		}
	}
};

Rule.prototype.getObject = function() {
	var minscale = -1;
	if(this.minscale != "" && this.minscale >= 0){
		minscale = this.minscale;
	}
	
	var maxscale = -1;
	if(this.maxscale != "" && this.maxscale >= 0){
		maxscale = this.maxscale;
	}
	
	var object = {
		id: this.id,
		name: this.name,
		title: this.title,
		abstract: '',
		filter: this.filter,
		minscale: minscale,
		maxscale: maxscale,
		order: this.order
	};
	return object;
};

Rule.prototype.setFilter = function(filter) {
	this.filter = filter;
};