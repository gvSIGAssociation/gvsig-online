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
 
 
var ColorTable = function(layerName, utils, rule_opts) {
	this.layerName = layerName;
	this.utils = utils;
	this.rule = null;
	this.json_data = null;
	this.legendFiles = null;
	
	if (rule_opts != null) {
		if (rule_opts.entries.length > 0) {
			this.rule = new Rule(0, $("#style-name").val(), $("#style-name").val(), rule_opts, this.utils);
			$('#rules').append(this.rule.getColorMapEntryUI());
			this.rule.registerCMEEvents();
			this.rule.previewRaster();
			this.loadRule(rule_opts.entries);
			
		} else {
			this.rule = new Rule(0, $("#style-name").val(), $("#style-name").val(), rule_opts, this.utils);
			$('#rules').append(this.rule.getColorMapEntryUI());
			this.rule.registerCMEEvents();
			this.rule.previewRaster();
			//this.rule.addColorMapEntry();
		}
	}	
};

ColorTable.prototype.addDefaultEntries = function() {
	this.rule = new Rule(0, $("#style-name").val(), $("#style-name").val(), null, this.utils);
	$('#rules').append(this.rule.getColorMapEntryUI());
	this.rule.registerCMEEvents();
//	this.rule.addColorMapEntry();
	this.rule.previewRaster();
};

ColorTable.prototype.getRule = function() {
	return this.rule;
};

ColorTable.prototype.setLegendFiles = function(files) {
	this.legendFiles = files;
};

ColorTable.prototype.loadRule = function(entries) {
	$("#table-entries-body-" + this.rule.id).empty();
	this.rule.removeAllEntries();
	
	for (var i=0; i<entries.length; i++) {
		var entry = JSON.parse(entries[i]);
		var options = entry[0].fields;
		this.rule.addColorMapEntry(options);	
	}
};

ColorTable.prototype.refreshMap = function() {
	this.utils.updateMap(this, this.layerName);
};

ColorTable.prototype.applyRampColor = function(json_data, min, max) {
	this.json_data = json_data;
	for(var j=0; j<this.rule.entries.length; j++){
		var entry = this.rule.entries[j];
		var current = entry["quantity"]
		var colr = this.utils.getColorFromRamp(json_data, min, max, current);
		var colr_aux = this.utils.rgba2hex(colr);
		entry["color"] = colr_aux["color"];
		entry["opacity"] = colr_aux["alpha"];
		$("#color-map-entry-preview-opacity-" + entry["id"]).text(colr_aux["alpha"]);
		entry.updatePreview();
	}
};

ColorTable.prototype.formatQuantity = function(value) {
	var n = Number(value);
	if (!isFinite(n)) {
		return 0;
	}
	return Math.round(n * 1e6) / 1e6;
};

ColorTable.prototype.getMinValueForInterval = function(min, max, it, numberOfIntervals){
	min = Number(min);
	max = Number(max);
	it = Number(it);
	numberOfIntervals = Number(numberOfIntervals);
	if (!isFinite(min)) {
		min = 0;
	}
	if (!isFinite(max)) {
		max = min;
	}
	if (!isFinite(it) || it <= 0 || !isFinite(numberOfIntervals) || numberOfIntervals <= 0) {
		return min;
	}
	if (it >= numberOfIntervals) {
		return max;
	}
	return min + ((max - min) / numberOfIntervals) * it;
};

ColorTable.prototype.save = function(layerId) {
	if (!beginStyleSave()) {
		return;
	}
	$("body").overlay();
	style = this.getStyleDef();
	
	
	var formData = new FormData();
	if(document.getElementById('has-custom-legend').checked) {
		formData.append('has_custom_legend', true);
		formData.append('style_data', JSON.stringify(style));
		if ($("#legend-file")[0].files.length > 0) {
			formData.append('file', $("#legend-file")[0].files[0]);
			
			$.ajax({
				type: "POST",
				async: false,
				cache: false,
		     	contentType: false,
		     	enctype: 'multipart/form-data',
		     	processData: false,	
				url: "/gvsigonline/symbology/color_table_add/" + layerId + "/",
				beforeSend:function(xhr){
					xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
				},
				data: formData,
				success: function(response){
					finishStyleSaveAttempt(response, function(){ $("body").overlayout(); });
				},
			    error: function(){
					finishStyleSaveAttempt(null, function(){ $("body").overlayout(); });
				}
			});
			
		} else {
			messageBox.show('warning', gettext('You must select a image'));
			$.overlayout();
			endStyleSave();
		}

		
	} else {
		formData.append('has_custom_legend', false);
		formData.append('style_data', JSON.stringify(style));
		
		$.ajax({
			type: "POST",
			async: false,
			cache: false,
	     	contentType: false,
	     	enctype: 'multipart/form-data',
	     	processData: false,	
			url: "/gvsigonline/symbology/color_table_add/" + layerId + "/",
			beforeSend:function(xhr){
				xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
			},
			data: formData,
			success: function(response){
				finishStyleSaveAttempt(response, function(){ $("body").overlayout(); });
			},
		    error: function(){
				finishStyleSaveAttempt(null, function(){ $("body").overlayout(); });
			}
		});
	}
};

ColorTable.prototype.load = function(min_raster, max_raster, numberOfIntervals) {
	$("#table-entries-body-" + this.rule.id).empty();
	this.rule.removeAllEntries();
	var count = parseInt(numberOfIntervals, 10);
	if (!isFinite(count) || count <= 0) {
		return;
	}
	var minVal = Number(min_raster);
	var maxVal = Number(max_raster);
	if (!isFinite(minVal)) {
		minVal = 0;
	}
	if (!isFinite(maxVal)) {
		maxVal = minVal;
	}
	var steps = count > 1 ? count - 1 : 1;
	var colors = this.utils.createColorRange('intervals', count);

	for (var i=0; i<count; i++) {
		var quantity = this.formatQuantity(this.getMinValueForInterval(minVal, maxVal, i, steps));
		this.rule.addColorMapEntry({quantity: quantity, label: String(quantity), color: colors[i]});
	}
	if(this.json_data != null){
		this.applyRampColor(this.json_data, minVal, maxVal);
	}
};

ColorTable.prototype.getStyleDef = function() {
	var entries = new Array();
	for (var i=0; i < this.rule.getEntries().length; i++) {
		var entry = {
			json: this.rule.getEntries()[i].toJSON(),
			order: i
		};
		entries.push(entry);
	}
	
	var style = {
		name: $('#style-name').val(),
		title: $('#style-title').val(),
		is_default: $('#style-is-default').is(":checked"),
		// Escala del estilo: antes no se enviaba y al reabrir salía vacía («Sin límite»)
		minscale: $('#symbol-minscale').val(),
		maxscale: $('#symbol-maxscale').val(),
		rule: this.rule.getObject(),
		entries: entries
	}
	
	return style;
}


ColorTable.prototype.update = function(layerId, styleId) {
	style = this.getStyleDef();
	
	var formData = new FormData();
	if(document.getElementById('has-custom-legend').checked) {
		formData.append('has_custom_legend', true);
		formData.append('style_data', JSON.stringify(style));
		
		var file_to_upload = null;
		var previous_image_loaded = false;
		if ($("#legend-file")[0].files.length > 0) {
			file_to_upload = $("#legend-file")[0].files[0];
		}else{
			if ($("#legend-file").attr("value").length > 0) {
				file_to_upload = $("#legend-file").attr("value");
				previous_image_loaded = true;
			}
		}
		if (file_to_upload != null || previous_image_loaded) {
			if(!previous_image_loaded){			
				formData.append('file', file_to_upload);
			}
			$.ajax({
				type: "POST",
				async: false,
				cache: false,
		     	contentType: false,
		     	enctype: 'multipart/form-data',
		     	processData: false,	
				url: "/gvsigonline/symbology/color_table_update/" + layerId + "/" + styleId + "/",
				beforeSend:function(xhr){
					xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
				},
				data: formData,
				success: function(response){
					if (response.success) {
						location.href = "/gvsigonline/symbology/style_layer_list/";
					} else {
						alertStyleError(response);
						$("body").overlayout();
					}
					
				},
			    error: function(){
			    	alertStyleError(null);
			    	$("body").overlayout();
			    }
			});
			
		} else {
			messageBox.show('warning', gettext('You must select a image'));
			$.overlayout();
		}

		
	} else {
		formData.append('has_custom_legend', false);
		formData.append('style_data', JSON.stringify(style));
		
		$.ajax({
			type: "POST",
			async: false,
			cache: false,
	     	contentType: false,
	     	enctype: 'multipart/form-data',
	     	processData: false,	
			url: "/gvsigonline/symbology/color_table_update/" + layerId + "/" + styleId + "/",
			beforeSend:function(xhr){
				xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
			},
			data: formData,
			success: function(response){
				if (response.success) {
					location.href = "/gvsigonline/symbology/style_layer_list/";
				} else {
					alertStyleError(response);
					$("body").overlayout();
				}
				
			},
		    error: function(){
		    	alertStyleError(null);
		    	$("body").overlayout();
		    }
		});
	}
};


ColorTable.prototype.updatePreview = function(layerId) {
	var self = this;
	//$("body").overlay();
	style = this.getStyleDef();

	$.ajax({
		type: "POST",
		async: false,
		url: "/gvsigonline/symbology/update_preview/" + layerId +  "/",
		beforeSend:function(xhr){
			xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
		},
		data: {
			style_data: JSON.stringify(style),
			style: 'CT'
		},
		success: function(response){
			if (response.success) {
				self.utils.reloadLayerPreview($('#style-name').val())
			} else {
				symbologyShowError(response);
			}

		},
		error: function(xhr){ symbologyShowError(xhr); }
	});
};