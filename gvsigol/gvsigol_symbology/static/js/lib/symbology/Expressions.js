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

function expressionOmitsValue(operation) {
	return operation == 'is_null' || operation == 'is_not_null';
}

// Valores distintos del campo para las sugerencias (datalist) de las expresiones.
// Se piden una sola vez por capa y campo, sin bloquear la página y con tope (SYMBOLOGY_VALUE_LIST_LIMIT).
var SYMBOLOGY_VALUE_LIST_LIMIT = 500;
var symbologyValueListCache = {};

function symbologyFetchFieldValues(layerName, field) {
	var key = layerName + '|' + field;
	if (!symbologyValueListCache[key]) {
		var layerConf = layerName.split(':');
		var request = $.ajax({
			type: 'POST',
			url: '/gvsigonline/services/get_unique_values/',
			data: {
				'layer_name': layerConf[1],
				'layer_ws': layerConf[0],
				'field': field,
				'limit': SYMBOLOGY_VALUE_LIST_LIMIT
			}
		});
		// Un fallo no se guarda: se reintenta la próxima vez
		request.fail(function() {
			delete symbologyValueListCache[key];
		});
		symbologyValueListCache[key] = request;
	}
	return symbologyValueListCache[key];
}

// Rellena el datalist `listSelector` con los valores del campo y conecta el cambio del
// input `inputSelector` con onChange. El input y su evento se preparan al momento; las
// sugerencias llegan cuando responde el servidor (si el datalist sigue en la página).
function symbologyLoadValueList(layerName, field, inputSelector, listSelector, currentValue, onChange) {
	var $input = $(inputSelector);
	$input.val(currentValue);
	$input.off('change.symbologyValues').on('change.symbologyValues', onChange);
	if (!layerName || layerName.split(':').length < 2 || !field) {
		return;
	}
	symbologyFetchFieldValues(layerName, field).done(function(response) {
		var $list = $(listSelector);
		if (!$list.length) {
			return;
		}
		$list.empty();
		$.each(response.values || [], function(index, option) {
			$list.append($('<option></option>').attr('value', option).text(option));
		});
	});
}

var Expressions = function(featureType, layerName, utils, previewUrl) {
	this.selected = null;
	this.featureType = featureType;
	this.layerName = layerName;
	this.previewUrl = previewUrl;
	this.utils = utils;
	this.rules = new Array();
	this.label = null;
	this.rules = new Array();
	this.expressions = new Array();
	this.expressions_counter = 0;
};

Expressions.prototype.showLabel = function() {
	if (this.label) {
		this.updateLabelForm();
		$('#modal-symbolizer').modal('show');

	} else {
		this.label = new TextSymbolizer(this.rule, this.layerName, null, this.utils);
		this.updateLabelForm();
		$('#modal-symbolizer').modal('show');
	}
};

Expressions.prototype.loadLabel = function(options) {
	if (this.label) {
		this.label = null;
		this.label = new TextSymbolizer(this.rule, this.layerName, options, this.utils);
		this.updateLabelForm();

	} else {
		this.label = new TextSymbolizer(this.rule, this.layerName, options, this.utils);
		this.updateLabelForm();
	}
};

Expressions.prototype.updateLabelForm = function() {
	$('#tab-menu').empty();
	$('#tab-content').empty();	

	$('#tab-menu').append(this.label.getTabMenu());

	$('#tab-content').append(this.label.getGeneralTabUI());
	$('#tab-content').append(this.label.getFontTabUI());
	$('#tab-content').append(this.label.getHaloTabUI());
	$('#tab-content').append(this.label.getFilterTabUI());
	$('.nav-tabs a[href="#label-general-tab"]').tab('show');
	this.label.registerEvents();

};

// Id para una regla nueva: máximo + 1 (como UniqueValues.addSingleValue). Con rules.length, tras
// borrar una regla el id chocaba con otro: «Editar filtro» y «Eliminar» actuaban sobre la equivocada.
Expressions.prototype.nextRuleId = function() {
	var nextId = 0;
	for (var j=0; j<this.rules.length; j++) {
		var ruleId = parseInt(this.rules[j].id);
		if (!isNaN(ruleId) && ruleId >= nextId) {
			nextId = ruleId + 1;
		}
	}
	return nextId;
};

Expressions.prototype.addNewRule = function() {
	var self = this;

	var id = this.nextRuleId();
	var name = gettext('rule') + '_' + id;
	var title = gettext('Rule') + ' ' + id;
	var minscale = $('#symbol-minscale').val();
	var maxscale = $('#symbol-maxscale').val();
	
	var options = {
			"id" : id,
			"name" : name,
			"title" : title,
			"abstract" : "",
			"filter" : "",
			"minscale" : minscale,
			"maxscale" : maxscale,
			"order" :  id
	}

	var rule = new Rule(id, name, title, options, this.utils);
	$('#rules').append(rule.getTableUI(true, 'expressions'));
	rule.registerEvents();
	rule.addSymbolizer();
	rule.preview();
	this.addRule(rule);

	$(".create-expression").off('click.expressions').on('click.expressions', function(e){
		e.preventDefault();
		self.getFilterFormUI(this.dataset.ruleid);
		$('#modal-expression').modal('show');
	});
};

Expressions.prototype.hasOtherValues = function() {
	for (var i = 0; i < this.rules.length; i++) {
		if (!this.rules[i].name.endsWith("_text") && SymbologyUtils.isElseFilter(this.rules[i].filter)) {
			return true;
		}
	}
	return false;
};

Expressions.prototype.addOtherValues = function() {
	if (this.hasOtherValues()) {
		messageBox.show('warning', gettext('There is already a rule for the other values'));
		return null;
	}
	var id = this.nextRuleId();
	var name = "rule_" + id;
	var title = gettext('Other values');
	var options = {
			"id" : id,
			"name" : name,
			"title" : title,
			"abstract" : "",
			"filter" : "",
			"minscale" : $('#symbol-minscale').val(),
			"maxscale" : $('#symbol-maxscale').val(),
			"order" : id
	};
	var self = this;
	var rule = new Rule(id, name, title, options, this.utils);
	rule.setFilter({operation: 'else'});
	$('#rules').append(rule.getTableUI(true, 'expressions'));
	rule.registerEvents();
	rule.addSymbolizer();
	rule.preview();
	this.addRule(rule);
	$('.delete-rule[data-ruleid="' + rule.id + '"]').on('click', function(e){
		self.deleteRule(this.dataset.ruleid);
	});
	return rule;
};

Expressions.prototype.getFilterFormUI = function(ruleid) {
	var self = this;

	$('#modal-expression-content').empty();
	this.expressions = [];
	this.expressions_counter = 0;
	
	var ui = '';
	ui += '<div class="box">';
	ui += 	'<div class="box-header with-border">';
	ui += 		'<h3 class="box-title">' + gettext('Expressions') + '</h3>';
	ui += 		'<div class="box-tools pull-right">';
	ui += 			'<div class="btn-group">';
	ui += 				'<button type="button" class="btn btn-sm btn-success">'+gettext("Add")+'</button>';
	ui += 				'<button type="button" class="btn btn-sm btn-success margin-r-5 dropdown-toggle" data-toggle="dropdown" aria-expanded="false">';
	ui += 					'<span class="caret"></span>';
	ui += 					'<span class="sr-only">Toggle Dropdown</span>';
	ui += 				'</button>';
	ui += 				'<ul class="dropdown-menu" role="menu">';
	ui += 					'<li><a id="add-and" data-ruleid="' + ruleid + '" href="#">'+gettext("AND expression")+'</a></li>';
	ui += 					'<li><a id="add-or" data-ruleid="' + ruleid + '" href="#">'+gettext("OR expression")+'</a></li>';
	ui += 				'</ul>';
	ui += 			'</div>';
	ui += 			'<button id="save-filter" data-ruleid="' + ruleid + '" class="btn btn-sm btn-default save-filter"><i class="fa fa-floppy-o margin-r-5"></i> ' + gettext('Save filter') + '</button>';
	ui += 		'</div>';
	ui += 	'</div>';
	ui += 	'<div class="box-body">';
	ui += 		'<div id="expressions-list" class="expressions-list">';
	ui += 		'</div>';
	ui += 	'</div>';
	ui += '</div>';

	$('#modal-expression-content').append(ui);
	
	var r = this.getRuleById(ruleid);
	if (r.filter && r.filter.length > 0){
		for (var i=0; i<r.filter.length; i++) {
			if (r.filter[i].type == 'expression') {
				var expression = {
					id: self.expressions_counter,
					type: 'expression',
					field: r.filter[i].field,
					operation: r.filter[i].operation,
					value: r.filter[i].value
				};
				self.expressions.push(expression);
				$('#expressions-list').append(self.addExpression(expression));
				var inputs = '';
				inputs += '<div class="col-md-12 form-group">';
				inputs += 	'<label>' + gettext('Value') + '</label>';
				inputs += 	'<input type="text" id="expression-value-select'+expression.id+'" class="form-control filter-component" list="expression-value-list'+expression.id+'">';
				inputs += 	'<datalist id="expression-value-list'+expression.id+'">';
				inputs += 	'</datalist>';
				inputs += '</div>';
				
				$('#expression-value'+expression.id).empty();
				if(!expressionOmitsValue(expression.operation)){
					$('#expression-value'+expression.id).append(inputs);
				}
				self.loadUniqueValues(expression.field, expression.id);
				$('#remove-expression' + self.expressions_counter).on('click', function(e){
					e.preventDefault();
					self.deleteExpression(this.dataset.expressionid);
					this.parentNode.parentNode.parentNode.remove();
				});
				self.registerFilterEvents(self.expressions_counter);
				self.expressions_counter = self.expressions_counter + 1;
				
			} else if (r.filter[i].type == 'and') {
				var andOperator = {
					id: self.expressions_counter,
					type: 'and'
				};
				self.expressions.push(andOperator);
				$('#expressions-list').append(self.addAndOperator(r));	
				$('#remove-and' + self.expressions_counter).on('click', function(e){
					e.preventDefault();
					self.removeOperatorExpression(this.dataset.expressionid, $(this));
				});
				self.registerFilterEvents(self.expressions_counter);
				self.expressions_counter = self.expressions_counter + 1;
				
			} else if (r.filter[i].type == 'or') {
				var orOperator = {
					id: self.expressions_counter,
					type: 'or'
				};
				self.expressions.push(orOperator);
				$('#expressions-list').append(self.addOrOperator(r));
				$('#remove-or' + self.expressions_counter).on('click', function(e){
					e.preventDefault();
					self.removeOperatorExpression(this.dataset.expressionid, $(this));
				});
				self.registerFilterEvents(self.expressions_counter);
				self.expressions_counter = self.expressions_counter + 1;
			}
		}
	}else{
		self.addNewExpression(ruleid);
	}
	
	for(var ix = 0; ix< self.expressions.length; ix++){
		if(self.expressions[ix].type == "expression"){
			$('#remove-expression' + self.expressions[ix].id).css("display", "none");
		}
	}
	$('#save-filter').on('click', function(){
		var ruleid = this.dataset.ruleid;
		var rule = self.getRuleById(ruleid);

		// Todas las condiciones completas (antes solo se miraba la primera y el guardado fallaba sin explicar)
		for(var k=0; k<self.expressions.length; k++){
			var cond = self.expressions[k];
			if(cond.type == 'expression' && self.expressions.length > 1 &&
					(!cond.field || !cond.operation ||
					 (!expressionOmitsValue(cond.operation) && (cond.value === undefined || cond.value === null || cond.value === '')))){
				messageBox.show('warning', gettext('Complete all the conditions of the filter or remove the empty ones'));
				return;
			}
		}
		if(self.expressions.length > 1 || 
				(self.expressions.length >0 && self.expressions[0].field != "" && self.expressions[0].operation != "" )){
			for(var i=0; i<self.expressions.length; i++){
				var expr = self.expressions[i];
				if(expressionOmitsValue(expr.operation)){
					delete expr["value"];
				}
			}
			rule.setFilter(self.expressions);
		}
		$('#modal-expression').modal('hide');
	});
	
	$('#add-new-expression').on('click', function(){
		self.addNewExpression(this.dataset.ruleid);
	});
	
	$('#add-and').on('click', function(){
		self.addANDExpression(this.dataset.ruleid);
		self.addNewExpression(this.dataset.ruleid);
	});
	
	$('#add-or').on('click', function(){
		self.addORExpression(this.dataset.ruleid);
		self.addNewExpression(this.dataset.ruleid);
	});

};

Expressions.prototype.addNewExpression = function(ruleid) {
	var self = this;
	
	var rule = self.getRuleById(ruleid);
	var expression = {
		id: self.expressions_counter,
		type: 'expression',
		field: '',
		operation: '',
		value: ''
	};
	self.expressions.push(expression);
	$('#expressions-list').append(self.addExpression(expression));
	$('#remove-expression' + self.expressions_counter).css("display", "none");
	$('#remove-expression' + self.expressions_counter).on('click', function(e){
		e.preventDefault();
		self.deleteExpression(this.dataset.expressionid);
		this.parentNode.parentNode.parentNode.remove();
	});
	self.registerFilterEvents(self.expressions_counter);
	self.expressions_counter = self.expressions_counter + 1;
};



Expressions.prototype.addANDExpression = function(ruleid) {
	var self = this;
	
	var rule = self.getRuleById(ruleid);
	var andOperator = {
		id: self.expressions_counter,
		type: 'and'
	};
	self.expressions.push(andOperator);
	$('#expressions-list').append(self.addAndOperator(rule));	
	$('#remove-and' + self.expressions_counter).on('click', function(e){
		e.preventDefault();
		self.removeOperatorExpression(this.dataset.expressionid, $(this));
	});
	self.registerFilterEvents(self.expressions_counter);
	self.expressions_counter = self.expressions_counter + 1;
};


Expressions.prototype.addORExpression = function(ruleid) {
	var self = this;
	
	var rule = self.getRuleById(ruleid);
	var orOperator = {
		id: self.expressions_counter,
		type: 'or'
	};
	self.expressions.push(orOperator);
	$('#expressions-list').append(self.addOrOperator(rule));
	$('#remove-or' + self.expressions_counter).on('click', function(e){
		e.preventDefault();
		self.removeOperatorExpression(this.dataset.expressionid, $(this));
	});
	self.registerFilterEvents(self.expressions_counter);
	self.expressions_counter = self.expressions_counter + 1;
};

Expressions.prototype.removeOperatorExpression = function(expressionid, component) {
	var self = this;
	
	var parent = component.parent().parent().parent();
	var next = parent.next();
	var nextbutton = next.find("button.btn-box-tool").first();
	nextxpressionid = nextbutton.attr("data-expressionid");
	self.removeExpression(expressionid, $(component));
	self.removeExpression(nextxpressionid, nextbutton);
};

Expressions.prototype.removeExpression = function(expressionid, component) {
	var self = this;
	
	self.deleteExpression(expressionid);
	component.parent().parent().parent().remove();
	// (el contador no baja: los ids de condición no se reutilizan)
};

Expressions.prototype.getExpressionById = function(id) {
	for (var i=0; i < this.expressions.length; i++) {
		if (this.expressions[i].id == id) {
			return this.expressions[i];
		}
	}
};

Expressions.prototype.updateExpression = function(id, field, operation, value) {
	for (var i=0; i < this.expressions.length; i++) {
		if (this.expressions[i].id == id) {
			this.expressions[i].field = field;
			this.expressions[i].operation = operation;
			if(expressionOmitsValue(operation)){
				delete this.expressions[i].value;
			}else{
				this.expressions[i].value = value;
			}
		}
	}
};

Expressions.prototype.deleteExpression = function(id) {
	for (var i=0; i < this.expressions.length; i++) {
		if (this.expressions[i].id == id) {
			this.expressions.splice(i, 1);
		}
	}
};

Expressions.prototype.addExpression = function(expression) {
	var self = this;
	var count = this.expressions_counter;
	var language = $("#select-language").val();
	var operations = this.utils.getFilterOperations();
	var fields = this.utils.getAlphanumericFields();
	var dataType = '';
	
	var ui = '';
	ui += '<div class="box">';
	ui += 	'<div class="box-header" style="padding: 18px;">';
	ui += 		'<div class="box-tools pull-right">';
	ui += 			'<button data-expressionid="'+count+'" id="remove-expression'+count+'" class="btn btn-box-tool gol-sym-remove-btn" title="' + gettext('Remove') + '" aria-label="' + gettext('Remove') + '" data-widget="collapse">';
	ui += 				'<i class="fa fa-times"></i>';
	ui += 			'</button>';
	ui += 		'</div>';
	ui += 	'</div>';
	ui += 	'<div class="box-body">';
	ui += 		'<div class="row">';
	ui += 			'<div class="col-md-6 form-group">';
	ui += 				'<label>' + gettext('Select field') + '</label>';
	ui += 				'<select data-expressionid="'+count+'" id="expression-field'+count+'" class="form-control expression-field">';
	ui += 					'<option disabled selected value> -- ' + gettext('Select field') + ' -- </option>';
	for (var i in fields) {
		var field_name = fields[i].name;
		var field_name_trans = fields[i]["title-"+language];
		if(!field_name_trans){
			field_name_trans = field_name;
		}
		if (expression.field == fields[i].name) {
			ui += 			'<option selected data-type="' + fields[i].binding + '" value="' + symbologyEscapeHtml(field_name) + '">' + symbologyEscapeHtml(field_name_trans) + '</option>';
			dataType = fields[i].binding;
		} else {
			ui += 			'<option data-type="' + fields[i].binding + '" value="' + symbologyEscapeHtml(field_name) + '">' + symbologyEscapeHtml(field_name_trans) + '</option>';
		}

	}	
	ui += 				'</select>';
	ui += 			'</div>';
	ui += 			'<div class="col-md-6 form-group">';
	ui += 				'<label>' + gettext('Select operation') + '</label>';
	ui += 				'<select data-expressionid="'+count+'" id="expression-operation'+count+'" class="form-control expression-operation">';
	ui += 					'<option disabled selected value> -- ' + gettext('Select operation') + ' -- </option>';
	for (var i in operations) {
		if (operations[i].value != 'is_between') {
			if (expression.operation == operations[i].value) {
				ui += 			'<option selected value="' + operations[i].value + '">' + operations[i].title + '</option>';
			} else {
				ui += 			'<option value="' + operations[i].value + '">' + operations[i].title + '</option>';
			}
		}	
	}	
	ui += 				'</select>';
	ui += 			'</div>';
	ui += 		'</div>';
	ui += 		'<div data-expressionid="'+count+'" id="expression-value'+count+'" class="row">';
	ui += 		'</div>';
	ui += 	'</div>';
	ui += '</div>';
	
	return ui;
};

Expressions.prototype.addAndOperator = function(rule) {
	var count = this.expressions_counter;
	
	var andOperator = '';
	andOperator += '<div class="box">';
	andOperator += 	'<div class="box-header" style="text-align: center; padding: 18px;">';
	andOperator += 		'AND';
	andOperator += 		'<div class="box-tools pull-right">';
	andOperator += 			'<button data-expressionid="'+count+'" id="remove-and'+count+'" class="btn btn-box-tool gol-sym-remove-btn" title="' + gettext('Remove') + '" aria-label="' + gettext('Remove') + '" data-widget="collapse">';
	andOperator += 				'<i class="fa fa-times"></i>';
	andOperator += 			'</button>';
	andOperator += 		'</div>';
	andOperator += 	'</div>';
	andOperator += '</div>';
	
	return andOperator;
};

Expressions.prototype.addOrOperator = function(rule) {
	var count = this.expressions_counter;
	
	var orOperator = '';
	orOperator += '<div class="box">';
	orOperator += 	'<div class="box-header" style="text-align: center; padding: 18px;">';
	orOperator += 		'OR';
	orOperator += 		'<div class="box-tools pull-right">';
	orOperator += 			'<button data-expressionid="'+count+'" id="remove-or'+count+'" class="btn btn-box-tool gol-sym-remove-btn" title="' + gettext('Remove') + '" aria-label="' + gettext('Remove') + '" data-widget="collapse">';
	orOperator += 				'<i class="fa fa-times"></i>';
	orOperator += 			'</button>';
	orOperator += 		'</div>';
	orOperator += 	'</div>';
	orOperator += '</div>';
	
	return orOperator;
};

Expressions.prototype.loadUniqueValues = function(field, expressionId) {
	var self = this;
	var expression = self.getExpressionById(expressionId);
	symbologyLoadValueList(this.layerName, field,
		'#expression-value-select' + expressionId, '#expression-value-list' + expressionId,
		expression ? expression.value : '',
		function() {
			var value = $('#expression-value-select' + expressionId).val();
			var field = $('#expression-field' + expressionId).val();
			var operation = $('#expression-operation' + expressionId).val();
			self.updateExpression(expressionId, field, operation, value);
		});
};


Expressions.prototype.registerFilterEvents = function(expressionId) {

	var self = this;

	$('#expression-field'+expressionId).on('change', function(e) {
		var operation = $('#expression-operation'+expressionId).val();
		if (expressionOmitsValue(operation)) {
			$('#expression-value'+expressionId).empty();
			self.updateExpression(expressionId, $('#expression-field'+expressionId).val(), operation, "");
			return;
		}
		var inputs = '';
		inputs += '<div class="col-md-12 form-group">';
		inputs += 	'<label>' + gettext('Value') + '</label>';
		inputs += 	'<input type="text" id="expression-value-select'+expressionId+'" class="form-control filter-component" list="expression-value-list'+expressionId+'">';
		inputs += 	'<datalist id="expression-value-list'+expressionId+'">';
		inputs += 	'</datalist>';
		inputs += '</div>';
		
		$('#expression-value'+expressionId).empty();
		$('#expression-value'+expressionId).append(inputs);

		var value = $('#expression-value-select'+expressionId).val();
		var field = $('#expression-field'+expressionId).val();
		var operation = $('#expression-operation'+expressionId).val();
		self.updateExpression(expressionId, field, operation, value);

		var value_orig = $('#expression-field'+expressionId).val();
		self.loadUniqueValues(value_orig, expressionId);
	});

	$('#expression-operation'+expressionId).on('change', function(e) {
		var id = $(this).attr("id");
		var value_selected = $("#"+id+" option:selected").val();
		if(!expressionOmitsValue(value_selected)){
			var inputs = '';
			inputs += '<div class="col-md-12 form-group">';
			inputs += 	'<label>' + gettext('Value') + '</label>';
			inputs += 	'<input type="text" id="expression-value-select'+expressionId+'" class="form-control filter-component" list="expression-value-list'+expressionId+'">';
			inputs += 	'<datalist id="expression-value-list'+expressionId+'">';
			inputs += 	'</datalist>';
			inputs += '</div>';
			
			$('#expression-value'+expressionId).empty();
			$('#expression-value'+expressionId).append(inputs);
	
			var value = $('#expression-value-select'+expressionId).val();
			var field = $('#expression-field'+expressionId).val();
			var operation = $('#expression-operation'+expressionId).val();
			self.updateExpression(expressionId, field, operation, value);
	
			var value_orig = $('#expression-field'+expressionId).val();
			self.loadUniqueValues(value_orig, expressionId);
		}else{
			$('#expression-value'+expressionId).empty();
			var field = $('#expression-field'+expressionId).val();
			var operation = $('#expression-operation'+expressionId).val();
			self.updateExpression(expressionId, field, operation, "");
		}
	});

};

Expressions.prototype.getRules = function() {
	return this.rules;
};

Expressions.prototype.getRuleById = function(id) {
	for (var i=0; i < this.rules.length; i++) {
		if (this.rules[i].id == id) {
			return this.rules[i];
		}
	}
};

Expressions.prototype.addRule = function(rule) {
	return this.rules.push(rule);
};

Expressions.prototype.deleteRule = function(id) {
	for (var i=0; i < this.rules.length; i++) {
		if (this.rules[i].id == id) {
			this.rules.splice(i, 1);
		}
	}
	var htmlRules = document.getElementById("rules");
	for (var i=0; i<htmlRules.children.length; i++) {
		if(htmlRules.children[i].dataset.ruleid == id) {
			htmlRules.removeChild(htmlRules.children[i]);
		}
	}
};

Expressions.prototype.load = function(selectedField, values) {
	$('#rules').empty();
	this.rules.splice(0, this.rules.length);
	for (var i=0; i<values.length; i++) {
		var ruleName = "rule_" + i;
		var ruleTitle = values[i];
		var minscale = $('#symbol-minscale').val();
		var maxscale = $('#symbol-maxscale').val();

		var options = {
				"id" : this.rules.length,
				"name" : ruleName,
				"title" : ruleTitle,
				"abstract" : "",
				"filter" : "",
				"minscale" : minscale,
				"maxscale" : maxscale,
				"order" :  i
		}

		var rule = new Rule(i, ruleName, ruleTitle, options, this.utils);
		var filter = {
				operation: 'is_equal',
				field: selectedField,
				value: values[i]
		};
		rule.setFilter(filter);
		$('#rules').append(rule.getTableUI(true, 'expressions'));
		rule.registerEvents();
		var colors = this.utils.createColorRange('random', values.length);
		rule.addSymbolizer({fill: colors[i]});
		rule.preview();
		this.addRule(rule);
	}
};

Expressions.prototype.loadRules = function(rules) {
	var self = this;
	$('#rules').empty();
	this.rules.splice(0, this.rules.length);
	for (var i=0; i<rules.length; i++) {
		var filter = "";
		if(rules[i].filter != ""){
			filter = JSON.parse(rules[i].filter);
		}
		var options = {
				"id" : rules[i].id,
				"name" : rules[i].name,
				"title" : rules[i].title,
				"abstract" : "",
				"filter" : filter,
				"minscale" : rules[i].minscale,
				"maxscale" : rules[i].maxscale,
				"order" : rules[i].order
		}

		var rule = new Rule(rules[i].id, rules[i].name, rules[i].title, options, this.utils);
		if(rules[i].filter != ""){
			var filter = JSON.parse(rules[i].filter);
			rule.setFilter(filter);
		}
		rule.removeAllSymbolizers();
		rule.removeLabel();

		if(!rules[i].name.endsWith("_text")){
			$('#rules').append(rule.getTableUI(true, 'expressions'));
		}

		for (var j=0; j<rules[i].symbolizers.length; j++) {
			var symbolizer = JSON.parse(rules[i].symbolizers[j].json);
			var order = rules[i].symbolizers[j].order;
			var options = symbolizer[0].fields;
			options['order'] = order;

			if (symbolizer[0].model == 'gvsigol_symbology.textsymbolizer' && rules[i].name.endsWith("_text")) {
				options['is_actived'] = true;
				options['title'] = rules[i].title;
				options['minscale'] = rules[i].minscale;
				options['maxscale'] = rules[i].maxscale;
				options['filter'] = "";
				if(rules[i].filter && rules[i].filter.length>0){
					options['filter'] = JSON.parse(rules[i].filter);
				}
				this.loadLabel(options);

			} else if (symbolizer[0].model == 'gvsigol_symbology.externalgraphicsymbolizer') {
				rule.addExternalGraphicSymbolizer(options);

			} else {
				if (symbolizer[0].model == 'gvsigol_symbology.textsymbolizer') {
					options['is_actived'] = true;
					rule.addTextSymbolizer(options);

				}else{
					rule.addSymbolizer(options);
				}
			}	

		}

		rule.registerEvents();
		rule.preview();
		this.addRule(rule);

		$(".create-expression").off('click.expressions').on('click.expressions', function(e){
			e.preventDefault();
			self.getFilterFormUI(this.dataset.ruleid);
			$('#modal-expression').modal('show');
		});
		if(!rules[i].name.endsWith("_text")){
			$('.delete-rule[data-ruleid="' + rule.id + '"]').on('click', function(e){
				self.deleteRule(this.dataset.ruleid);
			});
		}
	}
};

Expressions.prototype.refreshMap = function() {
	this.utils.updateMap(this, this.layerName);
};

Expressions.prototype.save = function(layerId) {
	if (!beginStyleSave()) {
		return;
	}
	$("body").overlay();
	style = this.getStyleDef();

	$.ajax({
		type: "POST",
		async: false,
		url: "/gvsigonline/symbology/expressions_add/" + layerId + "/",
		beforeSend:function(xhr){
			xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
		},
		data: {
			style_data: JSON.stringify(style)
		},
		success: function(response){
			finishStyleSaveAttempt(response, function(){ $("body").overlayout(); });
		},
		error: function(){
			finishStyleSaveAttempt(null, function(){ $("body").overlayout(); });
		}
	});
};

Expressions.prototype.update = function(layerId, styleId) {
	$("body").overlay();
	style = this.getStyleDef();

	$.ajax({
		type: "POST",
		async: false,
		url: "/gvsigonline/symbology/expressions_update/" + layerId + "/" + styleId + "/",
		beforeSend:function(xhr){
			xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
		},
		data: {
			style_data: JSON.stringify(style)
		},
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
};

Expressions.prototype.getStyleDef = function() {
	var minscale = $('#symbol-minscale').val();
	if(minscale == "" || minscale < 0){
		minscale = -1;
	}

	var maxscale = $('#symbol-maxscale').val();
	if(maxscale == "" || maxscale < 0){
		maxscale = -1;
	}


	var style = {
			name: $('#style-name').val(),
			title: $('#style-title').val(),
			minscale: minscale,
			maxscale: maxscale,
			is_default: $('#style-is-default').is(":checked"),
			rules: new Array()
	};

	for (var i=0; i<this.rules.length; i++) {
		if(!this.rules[i].name.endsWith("_text")){
			var symbolizers = new Array();
			for (var j=0; j < this.rules[i].getSymbolizers().length; j++) {
				var symbolizer = {
						type: this.rules[i].getSymbolizers()[j].type,
						json: this.rules[i].getSymbolizers()[j].toJSON(),
						order: this.rules[i].getSymbolizers()[j].order
				};
				symbolizers.push(symbolizer);
			}

			symbolizers.sort(function(a, b){
				return parseInt(a.order) - parseInt(b.order);
			});

			var rule = {
					rule: this.rules[i].getObject(),
					symbolizers: symbolizers
			};
			style.rules.push(rule);
		}
	}


	if (this.label != null && this.label.is_activated()) {
		var ruleName = "rule_" + this.rules.length +"_text";
		var ruleTitle = this.label.title;
		var l = {
				type: this.label.type,
				json: this.label.toJSON(),
				order: this.label.order
		};

		var options = {
				"id" : this.rules.length,
				"name" : ruleName,
				"title" : ruleTitle,
				"abstract" : "",
				"filter" : this.label.filterCode,
				"minscale" : this.label.minscale,
				"maxscale" :  this.label.maxscale,
				"order" :  this.label.order
		}
		var rl = new Rule(i, ruleName, ruleTitle, options, this.utils);
		var rule = {
				rule: rl.getObject(),
				symbolizers: [l]
		};
		style.rules.push(rule);
	}
	return style;
}


Expressions.prototype.updatePreview = function(layerId) {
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
			style: 'EX'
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

