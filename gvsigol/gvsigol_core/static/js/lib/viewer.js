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

var viewer = viewer || {};



/**
 * TODO
 */
viewer.core = {

	map: null,

	conf: null,

	toolbar: null,

	zoombar: null,

	tools: new Array(),

	legend: null,

	search: null,

	layerTree: null,
	
	activeToolbar: null,

	layerCount: 0,

	selectedFeatures: {},

	selectedFeatureIds: {},

	selectedFeatureSource: null,

	overviewmap: null,

	//Lista de botones para la tabla de atributos que se pueden registrar desde los plugins haciendo push
	attributeTableButtons: new Array(), 
	//Eventos de la tabla registrables desde plugins
	tableEvent: {
		'rowCallback': new Array()
	}, 

	initialize: function(conf, extraParams) {
		this.conf = conf;
		this._auth_count = 0;
		this._initialized = false;
		this._pendingLayers = {};
		if (this._auth_needed()) {
			this._authenticate();
		}
		else {
			this._refresh_token();
		}
		this.extraParams = extraParams;
		this._createMap();
		this._initToolbar();
		this._loadLayers();
		this._createWidgets();
		this._loadTools();
		this._initialized = true;
		if (!this._auth_needed()) {
			this._loadPendingLayers();
			this._loadWidgets();
		}
    },
    stringToBase64: function(s) {
		var byteArray = new TextEncoder().encode(s);
        const binString = Array.from(byteArray, (x) => String.fromCodePoint(x)).join("");
        return btoa(binString);
    },
	_authenticateServer: function(url, headers) {
		var self = this;
		$.ajax({
			url: url + "/wms",
			data: {
				'SERVICE': 'WMS',
				'VERSION': '1.1.1',
				'REQUEST': 'GetCapabilities'
			},
			async: true,
			xhrFields: {
				withCredentials: true
			},
			method: 'GET',
			headers: headers,
			error: function(jqXHR){
				var message = 'Error authenticating to ' + url + ' [ Error ' + jqXHR.status + ' - ' + jqXHR.statusText + ']';
				console.log(message);
				messageBox.show('warning', message);
			},
			success: function(resp){
				self._auth_count++;
				console.log('Authenticated to ' + url);
				self._loadPendingLayers(url);
				if (self._auth_done()) {
					console.log('Authentication finished.');
					self._loadWidgets();
				}
			}
		});
	},
	_auth_needed: function() {
		return (this.conf.user && !this.conf.remote_auth && this.conf.user.credentials);
	},
	_authenticate: function() {
		var self = this;
		var headers = {
			"Authorization": "Basic " + self.stringToBase64(self.conf.user.credentials.username + ":" + self.conf.user.credentials.password)
		};
		for (var i=0; i<self.conf.auth_urls.length; i++) {
			self._authenticateServer(self.conf.auth_urls[i], headers);
		}
		if (this.conf.auth_urls.length == 0) {
			self._loadWidgets();
		}
		else {
			// load data anyway after 10 seconds, to ensure they are loaded even if login fails
			setTimeout(function() {
				self._loadPendingLayers();
				self._loadWidgets();
			}, 10000);
		}
	},
	_auth_done() {
		if (this._auth_needed()) {
			return this._auth_count == this.conf.auth_urls.length;
		}	
		return true;
	},
	_refresh_token: async function () {
		try{
			if (viewer.core.conf.user 
				&& viewer.core.conf.user.refresh_token
				&& viewer.core.conf.user.refresh_url
				&& viewer.core.conf.user.client_id
			) {
				var url = viewer.core.conf.user.refresh_url;
				var client_id = viewer.core.conf.user.client_id;
				
				const response = await fetch(url, {
					method: 'POST',
					headers:{
						'Content-Type': 'application/x-www-form-urlencoded'
					},
					credentials: 'include',
					body: new URLSearchParams({
						'client_id': client_id,
						'grant_type': 'refresh_token',
						'refresh_token': viewer.core.conf.user.refresh_token,
						'scope': 'openid',
						'audience': client_id
					})
				});

				if (response.ok) {
					const responseJson = await response.json();
					viewer.core.conf.user.token = responseJson.access_token;
					viewer.core.conf.user.refresh_token = responseJson.refresh_token;
					setTimeout(viewer.core._refresh_token, 1000*(responseJson.expires_in-10));
				}
				else {
					console.log("refresh failed");
					console.log(response);
				}
			}
			else {
				console.log('refresh_token not available');
			}
		} catch (error) {
			console.error("There has been a problem with your fetch operation:", error);
		}
	},
    _createMap: function() {
    	var self = this;

    	var blank = new ol.layer.Tile({
    		id: this._nextLayerId(),
    		label: gettext('Blank'),
          	visible: false,
    	    source: new ol.source.XYZ({
    	       url: "data:image/gif;base64,R0lGODlhAQABAIAAAP///wAAACwAAAAAAQABAAACAkQBADs="
    	    })
    	});
    	blank.baselayer = true;
    	var default_layers = [blank];

		var mousePositionControl = new ol.control.MousePosition({
	        coordinateFormat: ol.coordinate.createStringXY(4),
	        projection: this.conf.viewer_default_crs,
	        className: 'custom-mouse-position-output',
	        target: document.getElementById('custom-mouse-position-output'),
	        undefinedHTML: '--------,--------'
	    });

		this.zoombar = new ol.control.Zoom();

		var wmsSource = new ol.layer.Tile({
			extent: [-13884991, 2870341, -7455066, 6338219],
			source: new ol.source.TileWMS({
			  url: 'https://ahocevar.com/geoserver/wms',
			  params: {'LAYERS': 'topp:states', 'TILED': true},
			  serverType: 'geoserver',
			  // Countries have transparency, so do not fade tiles:
			  transition: 0,
			})
		  });

		/*  var default_srs = 'EPSG:3857';
		  var projection = new ol.proj.get(default_srs);
		  var projectionExtent = projection.getExtent();
		  var size = ol.extent.getWidth(projectionExtent) / 256;
		  var resolutions = new Array(21);
		  var matrixIds = new Array(21);
		  for (var z = 0; z < 21; ++z) {
			  resolutions[z] = size / Math.pow(2, z);
			  matrixIds[z] = default_srs+':'+z;
		  }

		  var wmtsLayer = new ol.layer.Tile({
			source: new ol.source.WMTS({
				url: 'https://www.ign.es/wmts/pnoa-ma?request=GetCapabilities&service=WMTS',
				layer: 'OI.OrthoimageCoverage',
				format: 'image/jpeg',
				matrixSet: 'InspireCRS84Quad',
				tileGrid: new ol.tilegrid.WMTS({
					origin: ol.extent.getTopLeft(projectionExtent),
					resolutions: resolutions,
					matrixIds: matrixIds,
				}),
				style: 'default',
			}),
		});*/

		var interactions = ol.interaction.defaults({altShiftDragRotate:false, pinchRotate:false, shiftDragZoom: false});

		var view = new ol.View({
    		center: ol.proj.transform([parseFloat(self.conf.view.center_lon), parseFloat(self.conf.view.center_lat)], 'EPSG:4326', 'EPSG:3857'),
    		minZoom: 0,
    		maxZoom: self.conf.view.max_zoom_level,
			zoom: self.conf.view.zoom/*,
			zoomFactor: 1.5*/
    	});
		this.map = new ol.Map({
			interactions: interactions,
      		controls: [
      			this.zoombar,
				new ol.control.ScaleLine(),
      			//this.overviewmap,
      			mousePositionControl
      		],
      		renderer: 'canvas',
      		target: 'map',
      		layers: default_layers,
			view: view
		});
		
		if (self.conf.view.restricted_extent) {
			this.map.setView(
				new ol.View({
					extent: this.map.getView().calculateExtent(this.map.getSize()),   
					center: ol.proj.transform([parseFloat(self.conf.view.center_lon), parseFloat(self.conf.view.center_lat)], 'EPSG:4326', 'EPSG:3857'),
		    		minZoom: self.conf.view.zoom + 1,
		    		maxZoom: self.conf.view.max_zoom_level,
		        	zoom: self.conf.view.zoom + 1
				})
			);
		}
		if (self.conf.view.extent) {
			var view = self.map.getView();
			view.fit(self.conf.view.extent);
		}

		this.extentLayer = new ol.layer.Vector({
			source: new ol.source.Vector()
		});
		this.map.addLayer(this.extentLayer);

		var projectionSelect = document.getElementById('custom-mouse-position-projection');
	    projectionSelect.addEventListener('change', function(event) {
	    	mousePositionControl.setProjection(ol.proj.get(event.target.value));
	    });

		$(document).on('sidebar:opened', function(){
			$('.ol-scale-line').css('left', '408px');
			//$('.ol-bar').css('left', '408px');
			$('.custom-mouse-position').css('left', '580px');
		});

		$(document).on('sidebar:closed', function(){
			$('.ol-scale-line').css('left', '8px');
			//$('.ol-bar').css('left', '8px');
			$('.custom-mouse-position').css('left', '180px');
		});
    },

    _initToolbar: function() {
    	var self = this;

    	if (ol.has.TOUCH) {
    		$(".toolbar-button").css("font-size", "1.5em");
    	}

    	$('#toolbar').on( "control-active", function(e) {
    		  for (var i=0; i<self.tools.length; i++){
    			  if (e.target.id != self.tools[i].id) {
    				  if (self.tools[i].deactivable == true) {
    					  if (self.tools[i].active) {
        					  self.tools[i].deactivate();
        				  }
    				  }
    			  }
    		  }
    		  if (self.layerTree.getEditionBar()) {
    			  self.layerTree.getEditionBar().deactivateControls();
    		  }
    	});
    },

    _loadLayers: function() {
    	var self = this;
		var ajaxRequests = new Array();
		
		overviewSource = [];
		
		var layer_overview_id = parseInt(this.conf.layer_overview)

		for (var i=0; i<this.conf.layerGroups.length; i++) {
			var group = this.conf.layerGroups[i];
			for (var k=0; k<group.layers.length; k++) {
				var layerConf = group.layers[k];
				
				var checkTileLoadError = this.conf.check_tileload_error;
				if (layerConf.external) {
					this._loadExternalLayer(layerConf, group, checkTileLoadError, layer_overview_id);
				} else {
					this._loadInternalLayer(layerConf, group, checkTileLoadError, layer_overview_id);
				}
			}
		}
    	this._loadLayerGroups();

		if (! this.conf.custom_overview || overviewSource.length == 0){
			
			var oSource = new ol.source.OSM({
				url: 'https://{a-c}.tile.openstreetmap.de/{z}/{x}/{y}.png'
			});

			overviewSource.push(oSource);
		}

		if(overviewSource[0] != 'Image'){
			var overviewLayer = new ol.layer.Tile({source: overviewSource[0]});
		}else{
			var overviewLayer = new ol.layer.Image({source: overviewSource[1]});
		}

		overviewLayer.setVisible(true);

		this.overviewmap = new ol.control.OverviewMap({
			collapsed: false, 
			layers: [overviewLayer],
			collapseLabel: '»',
			label: '«'
		});

		this.map.addControl(this.overviewmap)
    },
	_loadPendingLayers: function(auth_url) { // layers to be loaded after authentication
		if (this._initialized) {
			if (!auth_url) {
				for (var i=0; i<this.conf.auth_urls.length; i++) {
					this._loadPendingLayers(this.conf.auth_urls[i]);
				}
				return;
			}
			if (this._pendingLayers[auth_url]) {
				var lyrId, layer;
				for (var i=0; i<this._pendingLayers[auth_url].length; i++) {
					lyrId = this._pendingLayers[auth_url][i];
					layer = this._getLayer(lyrId);
					if (layer) {
						layer.setVisible(true);
					}
				}
				delete this._pendingLayers[auth_url];
			}
		}
		else {
			var self = this;
			setTimeout(function() {
				self._loadPendingLayers(auth_url);
			}, 10000);
		}
	},
	_getLayer: function(lyrId) {
		var lyrs = this.map.getLayers().getArray();
		for (var i=0; i<lyrs.length; i++) {
			if (lyrs[i].get("id") === lyrId) {
				return lyrs[i];
			}
		}
		return null;
	},
    _createWidgets: function() {
    	this.layerTree = new layerTree(this.conf, this.map, this);
    	this.legend = new legend(this.conf, this.map);
		this.rawFilter = new RawFilter(this.conf, this.map);
		this.selectionTable = new SelectionTable(this.map);
    },
	_loadWidgets: function() {
		// load data for widgets requiring authenticated requests
		if (this._initialized) {
			this.legend.loadLegend();
		}
		else {
			var self = this;
			setTimeout(function() {
				self._loadWidgets();
			}, 10000);
		}
	},

	/**
	 * Projection units helpers — aligned with SPA createExternalVectorTileLayer.
	 * Metric <-> geographic tile reprojection is blocked (browser freeze risk).
	 */
	_isMetricProjectionUnits: function(units) {
		return units === 'm' || units === 'ft' || units === 'us-ft';
	},

	_isGeographicProjectionUnits: function(units) {
		return units === 'degrees';
	},

	_getProjectionUnits: function(code) {
		if (!code) {
			return null;
		}
		if (typeof code === 'number') {
			code = 'EPSG:' + code;
		} else {
			code = String(code).trim();
			if (/^\d+$/.test(code)) {
				code = 'EPSG:' + code;
			} else {
				var normalized = this._normalizeProjectionCode(code);
				if (normalized) {
					code = normalized;
				}
			}
		}
		try {
			var proj = ol.proj.get(code);
			if (proj && proj.getUnits()) {
				return proj.getUnits();
			}
		} catch (err) {
			/* fall through to heuristics */
		}
		// Fallbacks when proj4 has not registered the CRS yet
		if (code === 'EPSG:4326' || code === 'CRS:84' || code === 'EPSG:4258') {
			return 'degrees';
		}
		if (code === 'EPSG:3857' || code === 'EPSG:900913') {
			return 'm';
		}
		// Most projected EPSG codes used in gvSIG Online are metric (UTM, etc.)
		var epsgMatch = /^EPSG:(\d+)$/i.exec(code);
		if (epsgMatch) {
			var n = parseInt(epsgMatch[1], 10);
			if (n !== 4326 && n !== 4258 && n !== 4269) {
				return 'm';
			}
			return 'degrees';
		}
		return null;
	},

	_normalizeProjectionCode: function(code) {
		if (code == null || code === '') {
			return null;
		}
		if (typeof code === 'number') {
			return 'EPSG:' + code;
		}
		code = String(code).trim();
		if (/^\d+$/.test(code)) {
			return 'EPSG:' + code;
		}
		var m = /^(?:EPSG:)?(\d+)$/i.exec(code);
		if (m) {
			return 'EPSG:' + m[1];
		}
		// CRS:84 and http://www.opengis.net/def/crs/OGC/1.3/CRS84 are WGS84 lon/lat.
		if (/(^|[/:])CRS:?84$/i.test(code)) {
			return 'EPSG:4326';
		}
		var ogcEpsg = /EPSG[:\/]+(\d+)\s*$/i.exec(code);
		if (ogcEpsg) {
			return 'EPSG:' + ogcEpsg[1];
		}
		return code;
	},

	/**
	 * Project CRS for incompatibility checks. Prefer the UI selector (what the user
	 * sees as "map CRS"), then viewer_default_crs. Classic ol.View often stays on 3857.
	 */
	_getMapProjectionCodeForCheck: function() {
		var select = document.getElementById('custom-mouse-position-projection');
		if (select && select.value) {
			return select.value;
		}
		if (this.conf && this.conf.viewer_default_crs) {
			return this.conf.viewer_default_crs;
		}
		if (this.map && this.map.getView && this.map.getView().getProjection()) {
			return this.map.getView().getProjection().getCode();
		}
		return 'EPSG:3857';
	},

	/**
	 * CRS the layer is "defined in" for the warning message.
	 * Prefer native_srs over wmts_options.projection: GWC options are often rewritten to
	 * the project CRS (or 3857 fallback), which hides metric↔geographic mismatches.
	 */
	_getLayerDefinedProjectionCode: function(layerConf) {
		if (!layerConf) {
			return 'EPSG:3857';
		}
		if (layerConf.native_srs) {
			return layerConf.native_srs;
		}
		if (layerConf.crs && layerConf.crs.crs) {
			return layerConf.crs.crs;
		}
		if (layerConf.external_params && layerConf.external_params.srs) {
			return layerConf.external_params.srs;
		}
		return this._getLayerTileProjectionCode(layerConf);
	},

	_getLayerTileProjectionCode: function(layerConf) {
		if (!layerConf) {
			return 'EPSG:3857';
		}
		if (layerConf.wmts_options && layerConf.wmts_options.projection) {
			return layerConf.wmts_options.projection;
		}
		if (layerConf.external_params && layerConf.external_params.srs) {
			return layerConf.external_params.srs;
		}
		if (layerConf.native_srs) {
			return layerConf.native_srs;
		}
		if (layerConf.crs && layerConf.crs.crs) {
			return layerConf.crs.crs;
		}
		if (layerConf.type === 'MVT') {
			return 'EPSG:3857';
		}
		// Cached WMTS without wmts_options falls back to EPSG:3857 in _loadInternalLayer
		if (layerConf.cached) {
			return 'EPSG:3857';
		}
		return null;
	},

	_isMetricGeographicIncompatible: function(tileProjCode, mapProjCode) {
		tileProjCode = this._normalizeProjectionCode(tileProjCode);
		mapProjCode = this._normalizeProjectionCode(mapProjCode);
		if (!tileProjCode || !mapProjCode || tileProjCode === mapProjCode) {
			return false;
		}
		var tileUnits = this._getProjectionUnits(tileProjCode);
		var mapUnits = this._getProjectionUnits(mapProjCode);
		if (!tileUnits || !mapUnits) {
			return false;
		}
		var tileIsMetric = this._isMetricProjectionUnits(tileUnits);
		var tileIsGeographic = this._isGeographicProjectionUnits(tileUnits);
		var mapIsMetric = this._isMetricProjectionUnits(mapUnits);
		var mapIsGeographic = this._isGeographicProjectionUnits(mapUnits);
		return (tileIsMetric && mapIsGeographic) || (tileIsGeographic && mapIsMetric);
	},

	_formatProjectionIncompatibilityMessage: function(layerTitle, tileProjCode, mapProjCode) {
		var template = gettext("The layer '%(layer)s' is defined in %(tileProj)s but the map is in %(mapProj)s. Reprojection between metric and geographic systems is computationally very expensive and could freeze the browser. The layer will not be displayed in this projection.");
		var params = {
			layer: layerTitle || '',
			tileProj: tileProjCode,
			mapProj: mapProjCode
		};
		if (typeof interpolate === 'function') {
			return interpolate(template, params, true);
		}
		return template.replace(/%\((\w+)\)s/g, function(_, key) {
			return params[key] != null ? String(params[key]) : '';
		});
	},

	/**
	 * If layer-defined CRS and project/map CRS are metric <-> geographic incompatible,
	 * show the same warning as the SPA and return true (caller should skip the layer).
	 */
	_warnIfProjectionIncompatible: function(layerConf, tileProjCode) {
		var mapProjCode = this._normalizeProjectionCode(this._getMapProjectionCodeForCheck());
		// Use native/defined CRS for the check (not GWC-rewritten wmts_options.projection).
		var tileCode = this._normalizeProjectionCode(
			tileProjCode || this._getLayerDefinedProjectionCode(layerConf)
		);
		if (!this._isMetricGeographicIncompatible(tileCode, mapProjCode)) {
			// Still check tile grid CRS when it differs (e.g. native missing, GWC on 3857)
			var gridCode = this._normalizeProjectionCode(this._getLayerTileProjectionCode(layerConf));
			if (!gridCode || gridCode === tileCode ||
					!this._isMetricGeographicIncompatible(gridCode, mapProjCode)) {
				return false;
			}
			tileCode = gridCode;
		}
		var layerTitle = (layerConf && (layerConf.title || layerConf.name)) || '';
		var detail = this._formatProjectionIncompatibilityMessage(layerTitle, tileCode, mapProjCode);
		console.error(
			'CRITICAL: Cannot load layer "' + layerTitle + '" - incompatible projection units. ' +
			'Tile projection: ' + tileCode + ', Map projection: ' + mapProjCode + '.'
		);
		if (typeof messageBox !== 'undefined' && messageBox.show) {
			messageBox.show(
				'warning',
				detail,
				gettext('Error loading the layer')
			);
		}
		if (layerConf) {
			layerConf.visible = false;
			layerConf._projectionIncompatible = true;
		}
		return true;
	},

    _loadExternalLayer: function(externalLayer, group, checkTileLoadError, layer_overview_id) {
	    var self = this;
	    var visible = false;
	    var baselayer = false;
	    if (externalLayer['baselayer']) {
	    	baselayer = true;
	    	if (externalLayer['default_baselayer']) {
	    		visible = true;
	    	}
	    } else {
	    	visible = externalLayer['visible'];
	    }
	    if (self._selectableGroupDrawsChildren(group)) {
	    	visible = true;
	    } else if(group.visible && !(externalLayer['name'] && externalLayer['name'].indexOf('_') === 0 && externalLayer['is_vector'])){ visible = false; }

	    var layerId = this._nextLayerId();
	    externalLayer.id = layerId;

		if (externalLayer['type'] == 'MVT') {
			var mvtTileProj = (externalLayer.external_params && externalLayer.external_params.srs) || 'EPSG:3857';
			this._warnIfProjectionIncompatible(externalLayer, mvtTileProj);
			// Classic viewer does not render MVT; SPA handles VectorTile layers.
			return;
		}

		// Raster WMTS is reprojected by OpenLayers (3857/4326 → project CRS). The
		// metric↔geographic guard is for MVT, where that reprojection can freeze the browser.
		if (externalLayer['cached'] && externalLayer['type'] != 'WMTS') {
			var extTileProj = this._getLayerTileProjectionCode(externalLayer);
			if (extTileProj && this._warnIfProjectionIncompatible(externalLayer, extTileProj)) {
				return;
			}
		}

    	if (externalLayer['type'] == 'WMS') {
			var wmsSource = new ol.source.TileWMS({
				url: externalLayer['url'],
				crossOrigin: 'anonymous',
				params: {'LAYERS': externalLayer['layers'], 'FORMAT': externalLayer['format'], 'VERSION': externalLayer['version'], 'SRS': 'EPSG:3857', 'TRANSPARENT': 'TRUE'}
			});
			wmsSource.layer_name = externalLayer['name'];
			if (checkTileLoadError) {
				wmsSource.loadend = false;
				wmsSource.on('tileloadstart', function() {
					var time = 0;
					var pid;
					var _this = this;
					
					var eLayer = null;
					self.map.getLayers().forEach(function(layer){
						if (layer.layer_name == _this.layer_name) {
							eLayer = layer;
						}						
					}, _this);

					self._setTileLoadError(false, eLayer);
					pid = setInterval(function() {
						if (time < externalLayer['timeout']) {
							time += 1000;
						} else {
							if (!_this.loadend) {
								clearInterval(pid);
								if (eLayer) {
									self._setTileLoadError(true, eLayer);
								}
							}
		
						}
					}, 1000);
				
				});
				wmsSource.on('tileloadend', function() {
					this.loadend = true;
				
				});
				wmsSource.on('tileloaderror', function(e){
					var eLayer = null;
					self.map.getLayers().forEach(function(layer){
						if (layer.layer_name == this.layer_name) {
							eLayer = layer;
						}						
					}, this);
					
					if (eLayer) {
						if (this.getUrls()[0] == eLayer.cached_url) {
							self._setTileLoadError(true, eLayer);
							
						} else {
							if (eLayer.cached && eLayer.cached_url) {
								this.setUrl(eLayer.cached_url);
								this.updateParams({'LAYERS': eLayer.layer_name, 'FORMAT': eLayer.format, 'VERSION': eLayer.version, 'SRS': 'EPSG:3857', 'TRANSPARENT': 'TRUE'});
								
							} else {
								self._setTileLoadError(true, eLayer);
							}
						}
					}
					
					
				});
			}
			var wmsLayer = new ol.layer.Tile({
				id: layerId,
				source: wmsSource,
				visible: visible
			});
			
			wmsLayer.id = layerId;
			wmsLayer.wms_url = externalLayer['url'];
			wmsLayer.cached = externalLayer['cached'];
			wmsLayer.cached_url = externalLayer['cache_url'];
			wmsLayer.title = externalLayer['title'];
			wmsLayer.baselayer = baselayer;
			wmsLayer.queryable = true;
			wmsLayer.external = true;
			wmsLayer.imported = false;
			wmsLayer.detailed_info_enabled = externalLayer['detailed_info_enabled'];
			wmsLayer.detailed_info_button_title = externalLayer['detailed_info_button_title'];
			wmsLayer.detailed_info_html = externalLayer['detailed_info_html'];
			wmsLayer.layer_name = externalLayer['name'];			
			wmsLayer.setZIndex(parseInt(externalLayer.order));
			wmsLayer.infoFormat = externalLayer['infoformat'];
			wmsLayer.format = externalLayer['format'];
			wmsLayer.version = externalLayer['version'];
			if (!externalLayer['cached']) {
				wmsLayer.legend = externalLayer['url'] + '?SERVICE=WMS&VERSION=1.1.1&layer=' + externalLayer['layers'] + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on';
				wmsLayer.legend_no_auth = externalLayer['url'] + '?SERVICE=WMS&VERSION=1.1.1&layer=' + externalLayer['layers'] + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on';
			}
			wmsLayer.on('change:visible', function(){
				self.legend.reloadLegend();
			});

			this.map.addLayer(wmsLayer);

			if (externalLayer['layer_id'] == layer_overview_id){
				overviewSource.push(wmsSource)
			}
		}
    	
    	if (externalLayer['type'] == 'WMTS') {

			if (externalLayer.wmts_options && externalLayer.wmts_options.tileGrid) {
				// External WMTS is not registered in GWC; always use urls from
				// wmts_options (remote service). Passing cache_url would rewrite
				// requests to /gwc/service/wms and yield 400 Unknown layer.
				var wmtsSource = this._createWMTSTileSourceFromOptions(
					externalLayer.wmts_options,
					null
				);
			}
			else {
				var xmlDoc = null;
				try {
					xmlDoc = jQuery.parseXML(JSON.parse(externalLayer['capabilities']));
				} catch(err){
					xmlDoc = jQuery.parseXML(externalLayer['capabilities']);
					
				}
				try {
					var parser = new ol.format.WMTSCapabilities();
					var result = parser.read(xmlDoc);
					
					var wmts_options = ol.source.WMTS.optionsFromCapabilities(result, {
						matrixSet: externalLayer['matrixset'],
						layer: externalLayer['layers']
					});
				} catch(err){
					console.log(err);
					
				}		
			
    		
				try {
					wmts_options.crossOrigin = 'anonymous';
					var wmtsSource = new ol.source.WMTS(wmts_options);
				} catch(err){
					console.log(err);
					
				}
			}
			try {
				wmtsSource.layer_name = externalLayer['name'];
				if (checkTileLoadError) {
					wmtsSource.loadend = false;
					wmtsSource.on('tileloadstart', function() {
						var time = 0;
						var pid;
						var _this = this;

						var eLayer = null;
						self.map.getLayers().forEach(function(layer){
							if (layer.layer_name == _this.layer_name) {
								eLayer = layer;
							}						
						}, _this);

						self._setTileLoadError(false, eLayer);

						pid = setInterval(function() {
							if (time < externalLayer['timeout']) {
								time += 1000;
							} else {
								if (!_this.loadend) {
									clearInterval(pid);
									if (eLayer) {
										self._setTileLoadError(true, eLayer);
									}
								}
			
							}
						}, 1000);
					
					});
					wmtsSource.on('tileloadend', function() {
						this.loadend = true;
					
					});
					wmtsSource.on('tileloaderror', function(e){
						var eLayer = null;
						self.map.getLayers().forEach(function(layer){
							if (layer.layer_name == this.layer_name) {
								eLayer = layer;
							}						
						}, this);
						
						if (eLayer) {
							self._setTileLoadError(true, eLayer);
						}
						
						
					});
				}
				var wmtsLayer = new ol.layer.Tile({
					id: layerId,
					source: wmtsSource,
					visible: visible
				});
				wmtsLayer.id = layerId;
				wmtsLayer.baselayer = externalLayer['baselayer'];
				wmtsLayer.external = true;
				wmtsLayer.queryable = false;
				wmtsLayer.imported = false;
				wmtsLayer.layer_name = externalLayer['name'];
				wmtsLayer.title = externalLayer['title'];
				wmtsLayer.infoFormat = externalLayer['infoformat'];
				wmtsLayer.detailed_info_enabled = externalLayer['detailed_info_enabled'];
				wmtsLayer.detailed_info_button_title = externalLayer['detailed_info_button_title'];
				wmtsLayer.detailed_info_html = externalLayer['detailed_info_html'];
				wmtsLayer.setZIndex(parseInt(externalLayer.order));				
				self.map.addLayer(wmtsLayer);

				if (externalLayer['layer_id'] == layer_overview_id){
					overviewSource.push(wmtsSource)
				}

			} catch(err){
				console.log(err);
			}	
		}
    	else if (externalLayer['type'] == 'Bing') {
    		bingSource = new ol.source.BingMaps({
				key: externalLayer['key'],
				imagerySet: externalLayer['layers']
			})

			var bingLayer = new ol.layer.Tile({
				id: layerId,
				visible: visible,
				label: externalLayer['layers'],
				preload: Infinity,
				source: bingSource
			});
			bingLayer.baselayer = baselayer;
			bingLayer.layer_name = externalLayer['name'];
			bingLayer.setZIndex(parseInt(externalLayer.order));
			bingLayer.external = true;
			bingLayer.imported = false;
			this.map.addLayer(bingLayer);
			
			if (externalLayer['layer_id'] == layer_overview_id){
				
				overviewSource.push(bingSource)
			};

    	}

    	if (externalLayer['type'] == 'OSM') {
    		var osm_source = null;
    		if('url' in externalLayer && externalLayer['url'].length > 0){
    			osm_source = new ol.source.OSM({
    				url: externalLayer['url'],
    				crossOrigin: 'anonymous'
    			})
    		}else{
    			osm_source = new ol.source.OSM({
    				url: 'https://{a-c}.tile.openstreetmap.de/{z}/{x}/{y}.png',
    				crossOrigin: 'anonymous'
    			});
    		}
    		var osm = new ol.layer.Tile({
        		id: layerId,
            	label: externalLayer['title'],
              	visible: visible,
              	source: osm_source
            });
    		osm.baselayer = baselayer;
    		osm.external = true;
    		osm.imported = false;
			osm.layer_name = externalLayer['name'];
    		osm.setZIndex(parseInt(externalLayer.order));
			this.map.addLayer(osm);

			if (externalLayer['layer_id'] == layer_overview_id){
				overviewSource.push(osm_source)
			};
		}

    	if (externalLayer['type'] == 'XYZ') {
    		key = externalLayer['key']
			
			if (key){
				url = externalLayer['url'] + '?apikey=' + key
			}else{
				url = externalLayer['url']
			}

			xyzSource = new ol.source.XYZ({
				url: url,
				crossOrigin: 'anonymous'
		  })
			
			var xyz = new ol.layer.Tile({
    			id: layerId,
    			label: externalLayer['title'],
    		  	visible: visible,
    		  	source: xyzSource
    		});
    		xyz.baselayer = baselayer;
    		xyz.external = true;
    		xyz.imported = false;
			xyz.layer_name = externalLayer['name'];
    		xyz.setZIndex(parseInt(externalLayer.order));
			this.map.addLayer(xyz);
		
			if (externalLayer['layer_id'] == layer_overview_id){
				overviewSource.push(xyzSource)
			};

		}

	},
	_browserWmtsUrlsFromCacheUrl: function(cacheUrl) {
		if (!cacheUrl) {
			return [];
		}
		var base = cacheUrl;
		if (base.indexOf('://') === -1) {
			base = window.location.origin + (base.charAt(0) === '/' ? base : '/' + base);
		}
		if (base.indexOf('?') === -1) {
			base += (base.endsWith('/') ? '' : '/') + '?';
		}
		return [base];
	},
	_repairGeographicWmtsTileGrid: function(tileGrid, projection) {
		var metersPerDegree = 111319.49079327358;
		if (!tileGrid || (projection !== 'EPSG:4326' && projection !== 'EPSG:4258' && projection !== 'EPSG:4269')) {
			return tileGrid;
		}
		var resolutions = tileGrid.resolutions;
		if (!resolutions || !resolutions.length) {
			return tileGrid;
		}
		var maxRes = Math.max.apply(null, resolutions);
		if (!isFinite(maxRes)) {
			return tileGrid;
		}
		var next = $.extend({}, tileGrid);
		if (maxRes > 10) {
			next.resolutions = resolutions.map(function(r) {
				return Number(r) / metersPerDegree;
			});
		}
		var extent = next.extent;
		var invalidExtent = !extent || extent.length !== 4 ||
			(extent[2] - extent[0]) > 360.1 || (extent[3] - extent[1]) > 180.1 ||
			extent[0] < -180.1 || extent[2] > 180.1 ||
			extent[1] < -90.1 || extent[3] > 90.1;
		if (invalidExtent) {
			next.extent = [-180, -90, 180, 90];
		}
		return next;
	},

	_expandWmtsTileRanges: function(ranges, margin) {
		var expanded = [];
		for (var i = 0; i < ranges.length; i++) {
			var r = ranges[i];
			var valid = r && isFinite(r.minX) && isFinite(r.maxX) && isFinite(r.minY) && isFinite(r.maxY) &&
				r.minX <= r.maxX && r.minY <= r.maxY;
			expanded.push(valid ? {
				minX: r.minX - margin,
				maxX: r.maxX + margin,
				minY: r.minY - margin,
				maxY: r.maxY + margin
			} : null);
		}
		return expanded;
	},
	_createWMTSTileSourceFromOptions: function(wmtsOptions, cacheUrl) {
		var options = $.extend({}, wmtsOptions);
		if (cacheUrl) {
			options.urls = this._browserWmtsUrlsFromCacheUrl(cacheUrl);
		}
		options.projection = this._normalizeProjectionCode(options.projection) || options.projection;
		options.tileGrid = this._repairGeographicWmtsTileGrid(options.tileGrid, options.projection);
		var origins = options.tileGrid.origins;
		// GWC TileMatrixLimits / derived extent often clip valid tiles (missing vertical strip).
		// For cached GWC layers use a wide CRS extent and do not apply fullTileRanges to the
		// OL tile grid. The limits are still applied, with a 1-tile margin, when building the
		// tile URL: GWC answers 400 TileOutOfRange to tiles outside them (#19100).
		var gridExtent = options.tileGrid.extent;
		var applyTileLimits = true;
		if (cacheUrl) {
			applyTileLimits = false;
			var proj = ol.proj.get(options.projection);
			gridExtent = proj && proj.getExtent ? proj.getExtent() : null;
			if (!gridExtent) {
				gridExtent = [-20026376.39, -20026376.39, 20026376.39, 20026376.39];
			}
		}
		var tileGrid = new ol.tilegrid.WMTS({
			extent: gridExtent,
			origins: origins,
			resolutions: options.tileGrid.resolutions,
			matrixIds: options.tileGrid.matrixIds,
			tileSizes: options.tileGrid.tileSizes
		});
		if (applyTileLimits && options.tileGrid.fullTileRanges && options.tileGrid.fullTileRanges_ol4) {
			var fullTileRanges = [];
			for (var i=0; i<options.tileGrid.fullTileRanges_ol4.length; i++) {
				fullTileRanges.push(new viewer.olcustom.TileRange(
					options.tileGrid.fullTileRanges_ol4[i].minX,
					options.tileGrid.fullTileRanges_ol4[i].maxX,
					options.tileGrid.fullTileRanges_ol4[i].minY,
					options.tileGrid.fullTileRanges_ol4[i].maxY
				));
			}
			tileGrid.a = fullTileRanges; // nasty hack: minimized name for fullTileRanges
			tileGrid.fullTileRanges = options.tileGrid.fullTileRanges;
		} else if (cacheUrl && options.tileGrid.fullTileRanges) {
			tileGrid.fullTileRanges = this._expandWmtsTileRanges(options.tileGrid.fullTileRanges, 1);
		}
		var source = new ol.source.WMTS({
			urls: options.urls,
			layer: options.layer,
			matrixSet: options.matrixSet,
			format: options.format,
			projection: ol.proj.get(options.projection),
			requestEncoding: options.requestEncoding,
			tileGrid: tileGrid,
			style: options.style,
			dimensions: options.dimensions,
			wrapX: true
		});
		source.setTileUrlFunction(function(tileCoord, pixelRatio, projection) {
			var z = tileCoord[0];
			var x = tileCoord[1];
			var y = -tileCoord[2] - 1; // convertir OL → WMTS
			var tileGrid = this.getTileGrid();
			if (tileGrid.fullTileRanges) {
				var limits = tileGrid.fullTileRanges[z];
				if (limits && (x < limits.minX || x > limits.maxX ||
					y < limits.minY || y > limits.maxY)) {
					return undefined; // fuera de rango → no carga
				}
			}
			var baseUrl = this.getUrls()[0];
			if (!baseUrl.endsWith('?')) {
				baseUrl += '?';
			}
			var layer = this.getLayer();
			var matrixSet = this.getMatrixSet();
			var tileMatrixId = this.getTileGrid().getMatrixIds()[z];
			var format = this.getFormat();
			var style = this.getStyle();
			return baseUrl +
			"service=WMTS&request=GetTile&version=1.0.0" +
			"&layer=" + layer +
			"&style=" + style +
			"&tilematrixset=" + matrixSet +
			"&tilematrix=" + tileMatrixId +
			"&tilerow=" + y +
			"&tilecol=" + x +
			"&format=" + format;
		});
		return source;
	},
	_confNeedsSingleImage: function(layerConf) {
		if (!layerConf) {
			return false;
		}
		if (layerConf.single_image) {
			return true;
		}
		var styles = layerConf.styles || [];
		for (var i = 0; i < styles.length; i++) {
			var type = styles[i] && styles[i].type;
			if (type === 'MC' || type === 'CP') {
				return true;
			}
		}
		return false;
	},
	_loadInternalLayer: function(layerConf, group, checkTileLoadError, layer_overview_id) {
		var self = this;

		var layerId = this._nextLayerId();
		layerConf.id = layerId;
		var url = layerConf.wms_url;
		if (layerConf.cached) {
			url = layerConf.cache_url;
		}
		// The metric↔geographic guard only applies to vector tiles (MVT), as in the SPA.
		// Cached raster tiles (GWC/WMTS) are reprojected by OpenLayers without issue, so a
		// layer whose native CRS is EPSG:4326 (e.g. H3 grids) must load in a metric project.
		if (layerConf.type === 'MVT' && this._warnIfProjectionIncompatible(layerConf)) {
			return;
		}
		var wmsLayer = null;

		var visible, baselayer;
	    if (layerConf['baselayer']) {
	    	baselayer = true;
	    	if (layerConf['default_baselayer']) {
	    		visible = true;
	    	}
			else {
				visible = false;
			}
	    } else {
	    	visible = layerConf['visible'];
			baselayer = false;
	    }
	    if (self._selectableGroupDrawsChildren(group)) {
	    	visible = true;
	    } else if(group.visible && !(layerConf['name'] && layerConf['name'].indexOf('_') === 0 && layerConf['is_vector'])){ visible = false; }

		if (!layerConf.public && visible) {
			// visible authenticated layers should be loaded after login
			for (var uidx=0; uidx < self.conf.auth_urls.length; uidx++) {
				var auth_url = self.conf.auth_urls[uidx];
				if (url.indexOf(auth_url)!== -1) {
					if (!self._pendingLayers[auth_url]) {
						self._pendingLayers[auth_url] = [];
						
					}
					self._pendingLayers[auth_url].push(layerId);
					visible = false;
				}
			}
		}

	    var format = 'image/png';
	    if (layerConf.format) {
	    	format = layerConf['format'];
	    }
		var customLoadFunction = function(image, src) {
			var xhr = new XMLHttpRequest();
			xhr.open("GET", src);
			if (self.conf.user && self.conf.user.token) {
				xhr.setRequestHeader('Authorization', "Bearer " + self.conf.user.token);
				xhr.withCredentials = true;
			} else if (self._auth_needed()) {
				xhr.setRequestHeader('Authorization', "Basic " + self.stringToBase64(
					self.conf.user.credentials.username + ":" + self.conf.user.credentials.password
				));
				xhr.withCredentials = true;
			}
			xhr.responseType = "blob";
			xhr.onload = function () {
				if (xhr.status == 401) {
					console.log(xhr.getAllResponseHeaders());
					messageBox.show("error", "Geoserver session has expired. Logout from gvSIG Online and login again to reset the session");
				}
				else if (xhr.status == 403) {
					console.log(xhr.getAllResponseHeaders());
					messageBox.show("error", "You are not allowed to read the layer or Geoserver session has expired. Logout from gvSIG Online and login again to reset the session");
				}
				else if (xhr.status >= 400 || (xhr.getResponseHeader("content-type") || "").indexOf("xml") !== -1) {
					var reader = new FileReader();
					reader.addEventListener('loadend', function() {
						var code = self._getOgcExceptionCode(reader.result);
						if (code == 'LayerNotDefined') {
							messageBox.show("error", "The layer does not exists or Geoserver session has expired. Logout from gvSIG Online and login again to reset the session");
						}
						else if (code == 'TileOutOfRange' || code == 'InvalidDimensionValue') {
							// Not a real error: tile outside the layer bounds. Must be set
							// before the image fails, so the tileloaderror handler ignores it.
							image.ignoreTileError = true;
						}
						else {
							console.log("Tile load error: HTTP " + xhr.status + (code ? " " + code : ""));
						}
						image.getImage().src = "";
					});
					reader.readAsText(this.response);
				}
				else {
					var urlCreator = window.URL || window.webkitURL;
					var imageUrl = urlCreator.createObjectURL(this.response);
					image.getImage().src = imageUrl;
				}
			};
			xhr.send();
		};
		if (self._confNeedsSingleImage(layerConf)) {
			url = layerConf.wms_url || url;
			var wmsSource = new ol.source.ImageWMS({
				url: url,
				params: {'LAYERS': layerConf.workspace + ':' + layerConf.name, 'FORMAT': format, 'VERSION': '1.1.1'},
				serverType: 'geoserver'
			});
			if (self.conf.user && self.conf.user.token) {
				wmsSource.setImageLoadFunction(customLoadFunction);
			};
			wmsLayer = new ol.layer.Image({
				id: layerId,
				source: wmsSource,
				visible: visible
			});

			if (layerConf['layer_id'] == layer_overview_id){
				overviewSource.push('Image')
				overviewSource.push(wmsSource)
			};

		} else {
			if(url.endsWith('/gwc/service/wmts')){
				var default_srs = 'EPSG:3857';
				if (layerConf.wmts_options && layerConf.wmts_options.tileGrid) {
					var wmtsSource = this._createWMTSTileSourceFromOptions(layerConf.wmts_options, url);
				} else {
					var projection = new ol.proj.get(default_srs);
					var projectionExtent = projection.getExtent();
					var size = ol.extent.getWidth(projectionExtent) / 256;
					var resolutions = new Array(21);
					var matrixIds = new Array(21);
					for (var z = 0; z < 21; ++z) {
						resolutions[z] = size / Math.pow(2, z);
						matrixIds[z] = default_srs+':'+z;
					}

					var tileGrid = new ol.tilegrid.WMTS(
							{
								origin: ol.extent.getTopLeft(projectionExtent),
								resolutions: resolutions,
								matrixIds: matrixIds
							}
					);


					var wmtsSource = new ol.source.WMTS({
						layer: layerConf.workspace + ':' + layerConf.name,
						url: url,
						projection: projection,
						matrixSet: default_srs,
						format:format,
						tileGrid: tileGrid,
						wrapX: true
					});
				}
				if (self.conf.user && self.conf.user.token) {
					wmtsSource.setTileLoadFunction(customLoadFunction);
				};
		        var wmsLayer = new ol.layer.Tile({
			 		id: layerId,
			 		source: wmtsSource,
			 		visible: visible
			 	});
		        wmsLayer.baselayer = baselayer;
		        wmsLayer.layer_name=layerConf.workspace + ':' + layerConf.name;

				if (layerConf['layer_id'] == layer_overview_id){
					overviewSource.push(wmtsSource)
				};

			}else{
				var wmsParams = {
					'LAYERS': layerConf.workspace + ':' + layerConf.name,
					'FORMAT': format,
					'VERSION': '1.1.1'
				};
				if (layerConf.cached) {
					wmsParams['WIDTH'] = self.conf.tile_size;
					wmsParams['HEIGHT'] = self.conf.tile_size;
				}
				var wmsSource = new ol.source.TileWMS({
					url: url,
					params: wmsParams,
					serverType: 'geoserver'
				});
				if (self.conf.user && self.conf.user.token) {
					wmsSource.setTileLoadFunction(customLoadFunction);
				};
				
				wmsLayer = new ol.layer.Tile({
					id: layerId,
					source: wmsSource,
					visible: visible
				});
			}

			if (layerConf['layer_id'] == layer_overview_id){
				overviewSource.push(wmsSource)
			};
		}

		if(wmsLayer){
			wmsLayer.on('change:visible', function(){
				self.legend.reloadLegend();
			});
			wmsLayer.id = layerId;
			wmsLayer.baselayer = baselayer;
			wmsLayer.layer_name = layerConf.name;
			wmsLayer.wms_url = layerConf.wms_url;
			wmsLayer.wms_url_no_auth = layerConf.wms_url_no_auth;
			wmsLayer.wfs_url = layerConf.wfs_url;
			wmsLayer.wcs_url = layerConf.wcs_url;
			wmsLayer.wfs_url_no_auth = layerConf.wfs_url_no_auth;
			wmsLayer.cache_url = layerConf.cache_url;
			wmsLayer.title = layerConf.title;
			wmsLayer.abstract = layerConf.abstract;
			wmsLayer.detailed_info_enabled = layerConf.detailed_info_enabled;
			wmsLayer.detailed_info_button_title = layerConf.detailed_info_button_title;
			wmsLayer.detailed_info_html = layerConf.detailed_info_html;
			wmsLayer.metadata = layerConf.metadata || '';
			wmsLayer.metadata_url = layerConf.metadata_url || '';
			wmsLayer.legend = layerConf.legend;
			wmsLayer.legend_no_auth = layerConf.legend_no_auth;
			wmsLayer.legend_graphic = layerConf.legend_graphic;
			wmsLayer.legend_graphic_no_auth = layerConf.legend_graphic_no_auth;
			wmsLayer.queryable = layerConf.queryable;
			wmsLayer.is_vector = layerConf.is_vector;
			wmsLayer.write_roles = layerConf.write_roles;
			wmsLayer.is_view = layerConf.is_view === true;
			wmsLayer.namespace = layerConf.namespace;
			wmsLayer.workspace = layerConf.workspace
			wmsLayer.crs = layerConf.crs;
			wmsLayer.order = layerConf.order;
			wmsLayer.styles = layerConf.styles;
			wmsLayer.setZIndex(parseInt(layerConf.order));
			wmsLayer.conf = JSON.parse(layerConf.conf);
			wmsLayer.parentGroup = group.groupName;
			wmsLayer.groupCached = group.cached;
			wmsLayer.external = false;
			wmsLayer.imported = false;
			wmsLayer.allow_download = layerConf.allow_download;
			wmsLayer.allow_calculated_fields = layerConf.allow_calculated_fields;

			var latLong = new Array();
			for (i in layerConf.latlong_extent.split(',')) {
				latLong.push(parseFloat(layerConf.latlong_extent.split(',')[i]));
			}
			wmsLayer.latlong_extent = latLong;
			wmsLayer.time_resolution = layerConf.time_resolution;

			wmsLayer.setOpacity(layerConf.opacity);
			this.map.addLayer(wmsLayer);

			wmsLayer.getSource().layer_name = layerConf.name;

			if (checkTileLoadError) {
				wmsLayer.getSource().loadend = false;
				wmsLayer.getSource().on('tileloadstart', function() {
					var time = 0;
					var pid;
					var _this = this;

					var iLayer = null;
					self.map.getLayers().forEach(function(layer){
						if (layer.layer_name) {
							if (layer.layer_name === _this.layer_name) {
								iLayer = layer;
							}
						}
												
					}, _this);
					self._setTileLoadError(false, iLayer);

					pid = setInterval(function() {
						if (time < layerConf.timeout) {
							time += 1000;
						} else {
							if (!_this.loadend) {
								clearInterval(pid);
								if (iLayer) {
									self._setTileLoadError(true, iLayer);
								}

							}
		
						}
					}, 1000);
				
				});
				wmsLayer.getSource().on('tileloadend', function() {
					this.loadend = true;
				
				});
				wmsLayer.getSource().on('tileloaderror', function(e){
					if (self._shouldgnoreError(e.tile)) {
						return;
					}
					var iLayer = null;
					self.map.getLayers().forEach(function(layer){
						if (layer.layer_name) {
							if (layer.layer_name === this.layer_name) {
								iLayer = layer;
							}
						}
					}, this);
					if (iLayer) {
						self._setTileLoadError(true, iLayer);
					}
				});	
			}

			if (layerConf.real_time) {
				// Mismo criterio que la SPA (common/src/project/realTimeRefresh.js): 60 s si no hay valor
				// válido y nunca menos de 30 s, para no pedir el mapa cada segundo
				var updateInterval = parseInt(layerConf.update_interval, 10);
				if (!(updateInterval > 0)) {
					updateInterval = 60000;
				}
				updateInterval = Math.max(updateInterval, 30000);
				setInterval(function() {
					wmsLayer.getSource().updateParams({"_time": Date.now()});
				}, updateInterval);
			}

			if (layerConf['layer_id'] == layer_overview_id){
				overviewSource.push(wmsLayer.getSource())
			};
		}
	},

	_setTileLoadError: function(tileLoadError, layer){
		/*$('#' + eLayer.id).parent().css('color', '#ff0000');
		$('#' + eLayer.id).parent().children('input').prop( "checked", false );
		$('#' + eLayer.id).parent().children('input').css( "display", 'none' );
		var exclamation = $('#' + eLayer.id).parent().find('i.fa-exclamation-triangle');
		if (!exclamation) {
			$('#' + eLayer.id).parent().prepend('<i style="font-color: red;" class="fa fa-exclamation-triangle"></i>');
		}*/
		if (tileLoadError) {
			$('#' + layer.id).parent().css('color', '#ff0000');
			$('#' + layer.id).parent().children('input').prop( "checked", false );
			//$('#' + layer.id).parent().prepend('<i style="font-color: red;" class="fa fa-exclamation-triangle"></i>');
			layer.setVisible(false);

		} else {
			$('#' + layer.id).parent().css('color', '#444');

		}
	},

	_getOgcExceptionCode: function(text) {
		if (!text) {
			return null;
		}
		try {
			var xmlDoc = new DOMParser().parseFromString(text, "text/xml");
			var exception = xmlDoc.getElementsByTagName("ServiceException");
			if (exception.length > 0) {
				return exception[0].getAttribute('code');
			}
			exception = xmlDoc.getElementsByTagNameNS('*', 'Exception');
			if (exception.length > 0) {
				return exception[0].getAttribute('exceptionCode');
			}
		} catch (err) {}
		var match = /(?:exceptionCode|code)="([^"]+)"/.exec(text);
		return match ? match[1] : null;
	},

	//check if tile error is caused by a TileOutOfRange
	_shouldgnoreError: function(tile){
		if (tile.ignoreTileError) {
			return true;
		}
		var ignore = false;
		var tile_url = tile.getImage().src;
		if (!tile_url || tile_url.indexOf('blob:') === 0 ||
				tile_url === window.location.href || tile_url === document.baseURI) {
			return false;
		}
		var conf = (this && this.conf) || viewer.core.getConf() || {};
		var headers;
		if (conf.user && conf.user.token) {
			headers = {
				"Authorization": "Bearer " + conf.user.token
			}
		}
		else {
			headers = {};
		}
		$.ajax({
			url: tile_url,
			async: false,
			timeout: 3000,
			method: 'GET',
			xhrFields: { withCredentials: true },
			headers: headers,
			//headers: {
			//	"Authorization": "Basic " + btoa(self.conf.user.credentials.username + ":" + self.conf.user.credentials.password)
			//},
			error: function(error){
				if (error.responseText && (error.responseText.indexOf("TileOutOfRange") !== -1 || error.responseText.indexOf("InvalidDimensionValue") !== -1)) {
					ignore = true;
				}
			},
			success: function(resp){}
		});
		return ignore;		
	},

	_selectableGroupDrawsChildren: function(group) {
		return !!(group && group.selectable && group.allows_getmap && group.visible);
	},

	_loadLayerGroups: function() {
		var self = this;
		for (var i=0; i<this.conf.layerGroups.length; i++) {
			var group = this.conf.layerGroups[i];
			if (!group.basegroup && group.allows_getmap && !group.selectable) {
				var url = null;
				var params = null;
				var sourceOptions = null;
				var cached = group.cached;

				if (cached) {
					url = group.cache_endpoint;
					params = {'LAYERS': group.groupName, 'FORMAT': 'image/png', 'VERSION': '1.1.1', 'TILED': 'TRUE', 'WIDTH': '256', 'HEIGHT': '256'};
					// GeoWebCache only serves 256px tiles on EPSG:3857 / EPSG:4326.
					// Request that grid (HiDPI off) and let OpenLayers reproject onto the view.
					var mapUnits = this.map.getView().getProjection().getUnits();
					var wmsProjection = ol.proj.get(mapUnits === 'm' ? 'EPSG:3857' : 'EPSG:4326');
					sourceOptions = {
						url: url,
						params: params,
						serverType: 'geoserver',
						projection: wmsProjection,
						tileGrid: ol.tilegrid.createXYZ({
							extent: wmsProjection.getExtent(),
							tileSize: 256,
							maxZoom: 42
						}),
						hidpi: false
					};
				} else {
					url = group.wms_endpoint;
					params = {'LAYERS': group.groupName, 'FORMAT': 'image/png', 'VERSION': '1.1.0', 'WIDTH': '256', 'HEIGHT': '256'};
					sourceOptions = {
						url: url,
						params: params,
						serverType: 'geoserver'
					};
				}

				var layerGroupSource = new ol.source.TileWMS(sourceOptions);
				var layerGroup = new ol.layer.Tile({
					id: group.groupName,
					source: layerGroupSource,
					visible: group.visible
				});

				layerGroup.on('change:visible', function(){
					self.legend.reloadLegend();
				});
				layerGroup.baselayer = false;
				layerGroup.layer_name = group.groupName;
				layerGroup.wms_url = group.wms_endpoint;
				layerGroup.wms_url_no_auth = group.wms_endpoint;
				layerGroup.wfs_url = group.wfs_endpoint;
				layerGroup.title = group.groupTitle;
				layerGroup.legend = group.wms_endpoint + '?SERVICE=WMS&VERSION=1.1.1&layer=' + group.groupName + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on';
				layerGroup.legend_no_auth = group.wms_endpoint + '?SERVICE=WMS&VERSION=1.1.1&layer=' + group.groupName + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on';
				layerGroup.queryable = true;
				layerGroup.isLayerGroup = true;
				layerGroup.setZIndex(parseInt(group.groupOrder));
				this.map.addLayer(layerGroup);
			}
		}
	},

	_loadTools: function() {
		if (this.ifToolInConf('gvsigol_tool_navigationhistory')) {
			this.tools.push(new navigationHistory(this.map, this.conf));
		}
		if (this.ifToolInConf('gvsigol_tool_zoom')) {
			this.tools.push(new projectZoom(this.map, this.conf));
			this.tools.push(new DragZoomControl(this.map, this.conf));
		}
		if (this.ifToolInConf('gvsigol_tool_info')) {
			this.tools.push(new getFeatureInfo(this.conf, this.map, this.conf.tools.get_feature_info_control.private_fields_prefix));
		}
		if (this.ifToolInConf('gvsigol_tool_measure')) {
			//this.tools.push(new measureLength(this.map));
			//this.tools.push(new measureArea(this.map));
			//this.tools.push(new measureAngle(this.map));
			
			new MeasureToolBar(this.map);
			new ShowMeasureToolbar(this.map, this);
		}
		/*if (this.ifToolInConf('gvsigol_tool_export')) {
			this.tools.push(new exportToPDF(this.conf, this.map));
		}*/
		if (this.ifToolInConf('gvsigol_tool_location')) {
			this.tools.push(new geolocation(this.map));
		}
		if (this.ifToolInConf('gvsigol_tool_coordinate')) {
			this.tools.push(new searchByCoordinate(this.conf, this.map));
		}
		if (this.ifToolInConf('gvsigol_tool_coordinatecalc')) {
			this.tools.push(new coordinateCalculator(this.conf, this.map));
		}
		if (this.ifToolInConf('gvsigol_tool_shareview')) {
			this.tools.push(new shareView(this.conf, this.map, this.layerTree));
		}
		if (this.ifToolInConf('gvsigol_tool_selectfeature')) {
			//this.tools.push(new selectFeature(this.map, this));
			//this.tools.push(new selectFeatureByBuffer(this.map, this));
			new SelectToolBar(this.map);
		}
		this.tools.push(new cleanMap(this.map, this));

    	this.map.tools = this.tools;
	},
	
	getSelectionTable: function() {
    	return this.selectionTable;
    },

	setSelectionTable: function(table) {
    	this.selectionTable = table;
    },

    loadTool: function(tool) {
    	this.tools.push(tool);
    	this.map.tools.push(tool);
    },

    getTool: function(id) {
    	var tool = null;
    	for (var i=0; i<this.tools.length; i++) {
    		if (this.tools[i].id == id) {
    			tool = this.tools[i];
    		}
    	}
    	return tool;
    },

    ifToolInConf: function(toolId) {
    	var toolInConf = false;
    	var tools = this.conf.project_tools;
    	for (var i=0; i < tools.length; i++) {
    		if (tools[i].name == toolId) {
    			toolInConf = tools[i].checked
    		}
    	}
    	return toolInConf;
    },

    getLayerTree: function() {
    	return this.layerTree;
    },

    getLegend: function() {
    	return this.legend;
    },

    getMap: function(){
    	return this.map;
    },

    getExtraParams: function(){
    	return this.extraParams;
    },

    getConf: function(){
    	return this.conf;
    },
    
    setActiveToolbar: function(activeToolBar){
    	this.activeToolbar = activeToolBar;
    },
    
    getActiveToolbar: function(activeToolBar){
    	return this.activeToolbar;
    },

    _nextLayerId: function() {
    	return "gol-layer-" + this.layerCount++;
    },

    addSelectedFeaturesSource: function(layer, features){
    	if(features.length == 0){
    		return;
    	}

    	if(!(layer in this.selectedFeatures)){
    		this.selectedFeatures[layer] = features;
    		this.getSelectedFeaturesSource();
        	if(this.selectedFeatureSource != null){
        		this.getSelectedFeaturesSource().addFeatures(features);
        	}
    	}else{
    		var featuresToAdd = [];
    		for(var j=0; j<features.length; j++){
    			var founded = false;
	    		for(var i=this.selectedFeatures[layer].length-1; i>=0; i--){
	    			if(this.selectedFeatures[layer][i].getId() == features[j].getId()){
	    				this.getSelectedFeaturesSource().removeFeature(this.selectedFeatures[layer][i]);
	    				this.selectedFeatures[layer].splice(i, 1);
	    				founded = true;
	    			}
	    		}
	    		if(!founded){
	    			featuresToAdd.push(features[j]);
	    		}
    		}
    		if(this.selectedFeatures[layer].length == 0){
    			this.selectedFeatures[layer] = featuresToAdd;
    		}else{
    			this.selectedFeatures[layer] = this.selectedFeatures[layer].concat(featuresToAdd);
    		}
    		this.getSelectedFeaturesSource();
        	if(this.selectedFeatureSource != null){
        		this.getSelectedFeaturesSource().addFeatures(featuresToAdd);
        	}
    	}

    	document.dispatchEvent(new Event("selectionChange"));

    },

    clearSelectedFeatures: function(layer){
    	if(this.selectedFeatures[layer] != null){
    		for(var i=0; i<this.selectedFeatures[layer].length; i++){
    			var feature = this.selectedFeatures[layer][i];
    			self.getSelectedFeaturesSource().removeFeature(feature);
    		}
    	}
    	this.selectedFeatures[layer] = [];

    	document.dispatchEvent(new Event("selectionChange"));
    },

    clearAllSelectedFeatures: function(){
    	this.selectedFeatures = {};
    	this.getSelectedFeaturesSource().clear();

    	document.dispatchEvent(new Event("selectionChange"));
    },

    getSelectedFeaturesForLayer: function(layer){
    	if(!(layer in this.selectedFeatures)){
    		return [];
    	}
    	return this.selectedFeatures[layer];
    },

    getSelectedFeaturesSource: function(){
    	if(this.selectedFeatureSource == null){
    		this.selectedFeatureSource = new ol.source.Vector();
    		var selectLayer = new ol.layer.Vector({
				source: this.selectedFeatureSource,
			  	style: new ol.style.Style({
			    	fill: new ol.style.Fill({
			      		color: 'rgba(255, 255, 255, 0.2)'
			    	}),
			    	stroke: new ol.style.Stroke({
			      		color: '#0099ff',
			      		width: 2
			    	}),
			    	image: new ol.style.Circle({
			      		radius: 7,
			      		fill: new ol.style.Fill({
			        		color: '#0099ff'
			      		})
			    	})
			  	})
			});
			this.map.addLayer(selectLayer);
			selectLayer.setZIndex(100000);
    	}

    	return this.selectedFeatureSource;
    },
    

	getDownloadManager: function() {
		if (this.downloadManager === undefined) {
			this.downloadManager = new DownloadManagerUI();
		}
		return this.downloadManager;
	},

	disableTools: function(exceptTool, disableEditionControls) {
		if (disableEditionControls != false) { //in case not defined
			disableEditionControls = true;
		}
		if (exceptTool instanceof ol.control.Control) {
			var exceptToolObj = exceptTool;
			var exceptToolId = null;
		}
		else {
			var exceptToolObj = null;viewer.core
			var exceptToolId = exceptTool;
		}
		for (var i=0; i<this.tools.length; i++){
			if (!exceptToolId || (exceptToolId != this.tools[i].id)) {
				if (this.tools[i].deactivable == true) {
					if (this.tools[i].active) {
						this.tools[i].deactivate();
					}
				}
			}
		}
		if (viewer.core.getActiveToolbar() != null) {
			var activeControls = viewer.core.getActiveToolbar().getActiveControls();
			for (i=0; i<activeControls.length; i++) {
				if (!exceptToolObj || (exceptToolObj != activeControls[i])) {
					activeControls[i].setActive(false);
				}
			}
		}
		if (disableEditionControls && this.layerTree.getEditionBar()) {
			this.layerTree.getEditionBar().deactivateControls();
		}
	}
}

/**
 * Necessary since TileRange is internal in OL.
 */
viewer.olcustom = viewer.olcustom || {};
viewer.olcustom.TileRange = function(minX, maxX, minY, maxY) {
	this.minX = minX;
	this.maxX = maxX;
	this.minY = minY;
	this.maxY = maxY;
	// nasty hack: minimized names
	this.da = minX;
	this.ba = maxX;
	this.fa = minY;
	this.ja = maxY;
  };
  
viewer.olcustom.TileRange.prototype.contains = function(tileCoord) {
return this.containsXY(tileCoord[1], tileCoord[2]);
};

viewer.olcustom.TileRange.prototype.containsXY = function(x, y) {
return this.minX <= x && x <= this.maxX && this.minY <= y && y <= this.maxY;
};