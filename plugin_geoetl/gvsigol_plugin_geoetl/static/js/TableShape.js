
var jsonParams = [];
var formData = new FormData();

var listLabel=[];

var paramsTransTpl = gettext('Parameters: {}');

/*
 * Paleta de nodos (cabecera = categoría del nodo; puerto = tipo de dato):
 *  - Toda entrada (incluida ráster) → verde
 *  - Creadores → verde más oscuro
 *  - Transformadores clásicos → azul claro
 *  - IA (AI Text, Process data with AI) → amarillo
 *  - Predictivo → índigo pizarra (combina con el resto)
 *  - Herramientas ráster (no inputs) → rosa polvo (menos chillón que el fucsia)
 *  - Salidas → ámbar; visualizer → naranja
 * Puertos: tabla/PostGIS → casi negro; ráster → rosa polvo; modelo → índigo
 */
var ETL_NODE_STYLE = {
    input:      { header: '#83d0c9', gear: '#1a9a6c' },
    creator:    { header: '#5fad7e', gear: '#2d6a4f' },
    predictive: { header: '#5b6fa8', gear: '#3a4a78' },
    transform:  { header: '#71c7ec', gear: '#4682B4' },
    ai:         { header: '#c9a227', gear: '#8a7018' },
    // Todas las salidas (PostGIS, modelo, ráster, visualizer) → naranja suave
    output:     { header: '#e8832a', gear: '#b8651a' },
    visualizer: { header: '#e8832a', gear: '#b8651a' },
    raster:     { header: '#c9898a', gear: '#8f5a5c' },
    error:      '#e2504c'
};
window.ETL_NODE_STYLE = ETL_NODE_STYLE;
window.ETL_PREDICTIVE_TYPES = window.ETL_PREDICTIVE_TYPES || {};

/* Puertos: todos negros salvo ráster (rosa polvo). Se aplica a TODOS los nodos. */
var ETL_PORT_COLOR_DEFAULT = '#111111';
var ETL_PORT_COLOR_RASTER = '#8f5a5c';
window.ETL_PORT_COLOR_DEFAULT = ETL_PORT_COLOR_DEFAULT;
window.ETL_PORT_COLOR_RASTER = ETL_PORT_COLOR_RASTER;

function etlPaintPort(port, kind) {
    if (!port) {
        return port;
    }
    var k = kind || port.etlKind || 'table';
    port.etlKind = k;
    var color = (k === 'raster') ? ETL_PORT_COLOR_RASTER : ETL_PORT_COLOR_DEFAULT;
    try {
        if (typeof port.setBackgroundColor === 'function') {
            port.setBackgroundColor(color);
        }
        if (typeof port.setColor === 'function') {
            // Borde del mismo tono (más visible sobre el fondo blanco)
            port.setColor(color);
        }
        if (typeof port.setStroke === 'function') {
            port.setStroke(1.5);
        }
        if (typeof port.setDiameter === 'function') {
            port.setDiameter(12);
        }
        if (typeof port.repaint === 'function') {
            port.repaint();
        }
    } catch (err) { /* ignore */ }
    return port;
}
window.etlPaintPort = etlPaintPort;

(function etlPatchCreatePort() {
    if (typeof draw2d === 'undefined') {
        return;
    }
    function wrap(proto) {
        if (!proto || typeof proto.createPort !== 'function' || proto._etlCreatePortPatched) {
            return;
        }
        var original = proto.createPort;
        proto.createPort = function () {
            var port = original.apply(this, arguments);
            etlPaintPort(port, 'table');
            return port;
        };
        proto._etlCreatePortPatched = true;
    }
    if (draw2d.shape && draw2d.shape.basic && draw2d.shape.basic.Label) {
        wrap(draw2d.shape.basic.Label.prototype);
    }
    if (draw2d.shape && draw2d.shape.node && draw2d.shape.node.Node) {
        wrap(draw2d.shape.node.Node.prototype);
    }
})();

function etlChromeForType(type) {
    var t = String(type || '');
    if (t.indexOf('crea_') === 0) {
        return ETL_NODE_STYLE.creator;
    }
    // Todas las entradas comparten el verde (también input_Raster)
    if (t.indexOf('input_') === 0) {
        return ETL_NODE_STYLE.input;
    }
    if (t.indexOf('output_') === 0) {
        return ETL_NODE_STYLE.output;
    }
    if (t === 'trans_AIText' || t === 'trans_AIAction' || t.indexOf('trans_AI') === 0) {
        return ETL_NODE_STYLE.ai;
    }
    if (window.ETL_PREDICTIVE_TYPES[t]) {
        return ETL_NODE_STYLE.predictive;
    }
    if (t.indexOf('Raster') !== -1) {
        return ETL_NODE_STYLE.raster;
    }
    if (/Model|Predict|Stratified|RandomForest/i.test(t)) {
        return ETL_NODE_STYLE.predictive;
    }
    return ETL_NODE_STYLE.transform;
}

function etlApplyConfiguredChrome(icon, type, classLabel) {
    var chrome = etlChromeForType(type);
    if (icon && typeof icon.setColor === 'function') {
        icon.setColor(chrome.gear);
    }
    if (classLabel && typeof classLabel.setBackgroundColor === 'function') {
        classLabel.setBackgroundColor(chrome.header);
    }
    return chrome;
}
window.etlChromeForType = etlChromeForType;
window.etlApplyConfiguredChrome = etlApplyConfiguredChrome;

function getPerAttr(){
    var memento= this._super();
    var parametros;
    
    for (var i = 0; i < jsonParams.length; i++) {
        if(this.id == jsonParams[i]["id"]){
            parametros = jsonParams[i];
            break;
        }
    }

    // Título editable de la cajita (debe persistir al guardar el flujo)
    memento.name = this.classLabel.getText();
    // id corto visible en la cabecera (n1, n2…), el mismo que usa el asistente
    if (this.etlAlias) {
        memento.alias = this.etlAlias;
    }
    memento.entities   = [];
    
    try{
        this.children.each(function(i,e){
            if(i>0){ // skip the header of the figure
                memento.entities.push({
                    text:e.figure.getText(),
                    id: e.figure.id,
                    parameters: parametros ? parametros["parameters"] : undefined,
                    schema: parametros ? parametros["schema"] : undefined,
                    schemaold: parametros ? parametros["schema-old"] : undefined
                });
            }
        });
    }
    catch(err){
        // Seguir devolviendo memento (con name) aunque fallen entidades
    }
    return memento;
};

function isAlreadyInCanvas(jsonParams, jsonTask, ID){

    if(jsonParams.length == 0){

        jsonParams.push(jsonTask)

    } else {

        is = false

        for (i = 0; i < jsonParams.length; i++) {

            if(ID == jsonParams[i]["id"]){

                jsonParams[i] = jsonTask
                is = true
                break;

            };
        };

        if(is == false) {

            jsonParams.push(jsonTask)
        };
    };
};



function setColorIfIsOpened(jsonParams, type, ID, icon, classLabel){
    if (typeof registerEtlGearIcon === 'function') {
        registerEtlGearIcon(ID, icon);
    } else {
        // SchemaPropagator may load after; keep a local fallback map
        window._etlGearById = window._etlGearById || {};
        window._etlGearById[ID] = icon;
    }

    // Cabecera siempre en el tono de categoría (aunque aún no esté configurado)
    var label = classLabel;
    if (!label && icon && icon.getParent) {
        label = icon.getParent();
    }
    var chrome = etlChromeForType(type);
    if (label && typeof label.setBackgroundColor === 'function') {
        label.setBackgroundColor(chrome.header);
    }
    
    setTimeout(function(){
        for (var k = 0; k < jsonParams.length; k++) {
            if (jsonParams[k]['id'] == ID) {
                if (jsonParams[k]._schemaValid === false) {
                    icon.setColor(ETL_NODE_STYLE.error);
                    break;
                }
                etlApplyConfiguredChrome(icon, type, label);
                break;
            }
        }
    }, 1);
};

function getPathFile(fileType, ID){

    $('#select-file-button-'+ID).click(function (e) {
        window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");
    });

    $('#select-folder-button-'+ID).click(function (e) {
        window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");
    });

    window.filemanagerCallback = function(url) {

        var urlLower = url.toLowerCase();
        if(fileType == 'csv' && (urlLower.endsWith('.csv') || urlLower.endsWith('.txt'))){
            $("#"+fileType+"-file-"+ID).val("file://" + fm_directory + url)
        }else if(fileType == 'json' && urlLower.endsWith('.json') && ID != '0'){
            $("#"+fileType+"-file-"+ID).val("file://" + fm_directory + url)
        }else if(fileType == 'xml' && urlLower.endsWith('.xml') && ID != '0'){
            $("#"+fileType+"-file-"+ID).val("file://" + fm_directory + url)
        }else if(fileType == 'excel' && (urlLower.endsWith('.xls') || urlLower.endsWith('.xlsx'))){
            $("#"+fileType+"-file-"+ID).val("file://" + fm_directory + url)
        } else if(fileType == 'shp' && urlLower.endsWith('.shp')){
            $("#"+fileType+"-file-"+ID).val("file://" + fm_directory + url)
        } else if(fileType == 'gpkg' && urlLower.endsWith('.gpkg')){
            $("#"+fileType+"-file-"+ID).val("file://" + fm_directory + url)
            if (window._gpkgFileSelectedHandlers && typeof window._gpkgFileSelectedHandlers[ID] === 'function') {
                window._gpkgFileSelectedHandlers[ID]($("#"+fileType+"-file-"+ID).val());
            }
        } else if(fileType == 'kml-kmz' && (urlLower.endsWith('.kml') || urlLower.endsWith('.kmz'))){
            $("#"+fileType+"-file-"+ID).val("file://" + fm_directory + url)
        } else if(fileType == 'json' && urlLower.endsWith('.json') && ID == '0'){
            $("#etl_json_upload").val("file://" + fm_directory + url)
        } else if(fileType.endsWith('/')){
            $("#"+fileType.replace('/', '')+"-file-"+ID).val(fm_directory + url)
        } else if(fileType=='folder'){
            $("#folder-"+ID).val(fm_directory + url)
            delete fileType
        } else{
            messageBox.show('warning', gettext('File selected is not a ')+fileType)
        }
    }
};


////////////////////////////////////////////////  INPUTS /////////////////////////////////////////////////////////
//// INPUT INDENOVA ////
input_Indenova = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_Indenova",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text:"InDenova",
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
       
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-input-indenova-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('InDenova'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label form="db" class="col-form-label">'+gettext('API Connection:')+'</label>'+
                                '<select id="api-'+ID+'" class="form-control"></select>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('List urban procedures:')+'</label><br>'+
                                    '<a href="#" id="get-proced-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-download margin-r-5"></i>'+gettext('Get procedures')+'</a>'+
                                '</div>'+
                                '<div class="col-md-8 box-tools">'+
                                    '<label class="col-form-label">&nbsp;</label>'+
                                    '<select id="proced-list-'+ID+'" name="proced-list" multiple style="width: 100%; height:200px">'+
                                        '<option value="all">'+gettext('ALL')+'</option>'+
                                    '</select>'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-5">'+
                                    '<label class="col-form-label">'+gettext('idTram:')+'</label>'+
                                    '<input type="text" id="idtram-'+ID+'" class="form-control">'+
                                '</div>'+
                                '<div class="col-md-5">'+
                                    '<label class="col-form-label">'+gettext('Description:')+'</label>'+
                                    '<input type="text" id="description-'+ID+'" class="form-control">'+
                                '</div>'+
                                '<div class="col-md-2">'+
                                    '<label class="col-form-label">'+gettext('Add Procedure:')+'</label>'+
                                    '<button type="button" class="btn btn-default btn-sm" id="add-proced-'+ID+'"><i class="fa fa-plus" aria-hidden="true"></i></button>'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<div class="form-check">'+
                                        '<input type="radio" name="date-indenova-'+ID+'" class="form-check-input" id="check-init-date-'+ID+'" value="check-init-date">'+
                                        '<label for="init-date">'+gettext('From an initial date')+'</label>'+
                                    '</div>'+
                                    '<div class="form-check">'+
                                        '<input type="radio" name="date-indenova-'+ID+'" class="form-check-input" id="check-init-end-date-'+ID+'" value="check-init-end-date">'+
                                        '<label for="init-end-date">'+gettext('Between dates')+'</label>'+
                                    '</div>'+
                                '</div>'+
                                '<div class="col-md-4">'+
                                    '<input type="date" class="form-control" id="init-date-'+ID+'" name="init-date" placeHolder="dd/mm/yyyy"/>'+
                                    '<input type="date" class="form-control" id="end-date-'+ID+'" name="end-date" placeHolder="dd/mm/yyyy"/>'+
                                '</div>'+
                                '<div class="col-md-4">'+
                                    '<input type="checkbox" name="checkbox-init-indenova" id="checkbox-init-'+ID+'" value=""/>'+
                                    '<label for="checkbox">'+gettext('Current date for initial')+'</label>'+
                                    '<br>'+
                                    '<input type="checkbox" name="checkbox-end-indenova" id="checkbox-end-'+ID+'" value=""/>'+
                                    '<label for="checkbox">'+gettext('Current date for end')+'</label>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-indenova-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        var context = this

        $('#end-date-'+ID).prop('disabled', true)
        $("#checkbox-"+ID).prop('disabled', true)

        for(i=0;i<dbc.length;i++){

            if(dbc[i].type == 'indenova'){
                $('#api-'+ID).append(
                    '<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>'
                );
            }
        };

        $("#add-proced-"+ID).click(function() {

            if($("#idtram-"+ID).val() != ''){                
                if (typeof get_ === 'undefined'){
                    get_ = []
                    $("#proced-list-"+ID+" option").each(function()
                        {  
                            if ($(this).val() != 'all'){
                                get_.push([$(this).val(), $(this).text()])
                            }
                        }
                    );
                }
                
                $('#proced-list-'+ID).append('<option value="'+$("#idtram-"+ID).val()+'">'+$("#idtram-"+ID).val()+' - '+$("#description-"+ID).val()+'</option>')
                get_.push([$("#idtram-"+ID).val(), $("#idtram-"+ID).val()+' - '+$("#description-"+ID).val()])

            }

        })

        $('input:radio[name="date-indenova-'+ID+'"]').change(function(){
            if ($('#check-init-date-'+ID).is(':checked')){
                
                $('#end-date-'+ID).prop('disabled', true)
                $('#end-date-'+ID).val("")
                $("#checkbox-"+ID).prop('disabled', true)
                $("#checkbox-"+ID).prop('checked', false)
                
            }
            else{
            
                $('#end-date-'+ID).prop('disabled', false)
                $("#checkbox-"+ID).prop('disabled', false)
            }
        });

        //checkendtoday = false
        $("#checkbox-end-"+ID).click(function() {
            if($("#checkbox-end-"+ID).is(':checked')){
                //checkendtoday = true
                //let today = new Date().toISOString().slice(0, 10)
                $('#end-date-'+ID).val("")
            }//else{                checkendtoday = false            }
        });

        //checkinittoday = false
        $("#checkbox-init-"+ID).click(function() {
            if($("#checkbox-init-"+ID).is(':checked')){
                //checkinittoday = true
                //let today = new Date().toISOString().slice(0, 10)
                $('#init-date-'+ID).val("")
            }//else{                checkinittoday = false            }
        });

        $('#proced-list-'+ID).click(function(){
            if($(this).val()=='all'){
                $('#proced-list-'+ID+' option').prop('selected', true)
            }
        });

        $('#get-proced-'+ID).click(function(){
                
            $(this).hover(function(){
                $(this).css('cursor','wait');
                
            });
            
            var paramsProced = {"id": ID,
            "parameters": [
                {"api": $('#api-'+ID).val()}
                /*{"domain": $('#domain-'+ID).val(),
                "api-key": $('#api-key-'+ID).val(),
                "client-id": $('#client-id-'+ID).val(),
                "secret": $('#secret-'+ID).val()
                }*/
            ]};

            var formDataProced = new FormData();

            formDataProced.append('jsonParamsProced', JSON.stringify(paramsProced))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_proced_indenova/',
                data: formDataProced,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    $('#proced-list-'+ID).empty()
                    $('#proced-list-'+ID).append('<option value="all">'+gettext('ALL')+'</option>')
                    
                    $('#get-proced-'+ID).hover(function(){
                        $(this).css('cursor','pointer');
                    });

                    get_ = []
                    
                    for(i=0;i<data.length;i++){
                        $('#proced-list-'+ID).append('<option value="'+data[i][0]+'">'+data[i][0]+' - '+data[i][1]+'</option>')
                        get_.push([data[i][0], data[i][0]+' - '+data[i][1]])
                    };
                },
                error: function(){
                    $('#get-proced-'+ID).hover(function(){
                        $(this).css('cursor','pointer');
                    });
                }
            })
        });
        
        icon.on("click", function(){

            $('#dialog-input-indenova-'+ID).modal('show')

            if ($('#check-init-date-'+ID).is(':checked')){
                
                $('#end-date-'+ID).prop('disabled', true)
                $('#end-date-'+ID).val("")
                $("#checkbox-"+ID).prop('disabled', true)
                $("#checkbox-"+ID).prop('checked', false)
                
            }
            else{
            
                $('#end-date-'+ID).prop('disabled', false)
                $("#checkbox-"+ID).prop('disabled', false)
            }
        });

        $('#input-indenova-accept-'+ID).click(function() {

            if($("#checkbox-init-"+ID).is(':checked')){
                $("#checkbox-init-"+ID).val("true")
                
                //let today = new Date().toISOString().slice(0, 10)
                
            }else{
                $("#checkbox-init-"+ID).val("")
            };

            if($("#checkbox-end-"+ID).is(':checked')){
                $("#checkbox-end-"+ID).val("true")
                //let today = new Date().toISOString().slice(0, 10)
                
            }else{
                $("#checkbox-end-"+ID).val("")
            };

            if (typeof get_ === 'undefined'){
                get_ = []
                $("#proced-list-"+ID+" option").each(function()
                    {  
                        if ($(this).val() != 'all'){
                            get_.push([$(this).val(), $(this).text()])
                        }
                        
                    }
                );
            }

            var paramsIndenova = {"id": ID,
            "parameters": [
                {   
                    "get_proced-list": get_,
                    "api": $('#api-'+ID).val(),
                    "proced-list": $('#proced-list-'+ID).val(),
                    "init-date": $('#init-date-'+ID).val(),
                    "end-date": $('#end-date-'+ID).val(),
                    "checkbox-end": $("#checkbox-end-"+ID).val(),
                    "checkbox-init": $("#checkbox-init-"+ID).val(),
                    "date-indenova":$('input:radio[name="date-indenova-'+ID+'"]:checked').val()
                }
            ]};

            var formDataIndenova = new FormData();

            formDataIndenova.append('jsonParamsIndenova', JSON.stringify(paramsIndenova))
            $("#canvas-parent").css('cursor','wait');
            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_indenova/',
                data: formDataIndenova,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    paramsIndenova['schema'] = data
                    paramsIndenova['parameters'][0]['schema'] = data
                    
                    passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
                    
                    isAlreadyInCanvas(jsonParams, paramsIndenova, ID)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

                    icon.setColor('#1a9a6c')
                    
                    $('#dialog-input-indenova-'+ID).modal('hide')

                    $("#canvas-parent").css('cursor','default');
                }
            })
        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text:gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	     var output= label.createPort("output");
	     
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
	     }
         
         listLabel.push([this.id, [], [output.name]])
         
         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// INPUT SEGEX ////
input_Segex = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_Segex",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text:"SEGEX",
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
       
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-input-segex-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('SEGEX'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+

                            '<div>'+
                                '<label form="db" class="col-form-label">'+gettext('API Connection:')+'</label>'+
                                '<select id="api-'+ID+'" class="form-control"></select>'+
                            '</div>'+

                            '<div>'+
                                '<label class="col-form-label" >'+gettext('Types of georeferences in the entity')+':</label><br>'+
                                '<a href="#" id="get-types-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-download margin-r-5"></i>'+gettext('Get types')+'</a>'+
                            '</div>'+
                            '<div class="box-tools">'+
                                '<br><select id="types-list-'+ID+'" name="types-list" multiple style="width: 100%; height:200px">'+
                                    '<option value="all">'+gettext('ALL')+'</option>'+
                                '</select>'+
                            '</div>'+

                            '<div>'+
                                '<label>'+gettext('Choose date')+'</label><br>'+
                                    '<div >'+
                                    
                                        '<input  type="radio" name="date-segex-'+ID+'"  id="check-no-date-'+ID+'" value="check-no-date">'+	
                                        '<label  for="no-date">'+gettext('No date, download all')+'</label>'+

                                        '<input  type="radio" name="date-segex-'+ID+'"  id="check-init-date-'+ID+'" value="check-init-date">'+	
                                        '<label  for="init-date">'+gettext('From an initial date')+'</label>'+

                                        '<input  type="radio" name="date-segex-'+ID+'"  id="check-init-end-date-'+ID+'" value="check-init-end-date">'+	
                                        '<label  for="init-end-date">'+gettext('Between dates')+'</label>'+

                                    '</div>'+
                            '</div>'+
                            
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Init date')+'</label>'+
                                    '<input type="datetime-local" class="form-control" id="init-date-'+ID+'" name="init-date"/>'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('End date')+'</label>'+
                                    '<input type="datetime-local" class="form-control" id="end-date-'+ID+'" name="end-date"/>'+
                                '</div>'+
                            '</div>'+
                            
                            '<div>'+
                                '<input type="radio" name="init-segex-'+ID+'" id="init-'+ID+'" value="init"/>'+
                                '<input type="number" id="minute-before-'+ID+'" value="0" size ="3"/>'+
                                '<label for="radio"> '+gettext('Minutes before the current date for the init date')+'</label>'+
                            '</div>'+
                            '<div>'+
                                '<input type="radio" name="init-segex-'+ID+'" id="init-guaranteed-'+ID+'" value="init-guaranteed"/>'+
                                '<label for="radio" data-toggle-second="tooltip" data-placement="top" title="'+gettext('If files of the selected type of georeference have not been previously requested, this option will fail.')+'"> '+gettext('Last date guaranteed for the init date.')+'</label>'+
                            '</div>'+
                            '<div>'+
                                '<input type="checkbox" name="checkbox-end-segex" id="checkbox-end-'+ID+'" value=""/>'+
                                '<label for="checkbox">'+gettext('Current date for end')+'</label>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-segex-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        var context = this

        for(i=0;i<dbc.length;i++){

            if(dbc[i].type == 'segex'){
                $('#api-'+ID).append(
                    '<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>'
                );
            }
        };

        $('#init-date-'+ID).prop('disabled', true)
        $('#end-date-'+ID).prop('disabled', true)
        $("#init-"+ID).prop('disabled', true)
        $("#checkbox-end-"+ID).prop('disabled', true)
        $("#minute-before-"+ID).prop('disabled', true)

        $('input:radio[name="date-segex-'+ID+'"]').change(function(){
            if ($('#check-no-date-'+ID).is(':checked')){
                
                $('#init-date-'+ID).prop('disabled', true)
                $('#init-date-'+ID).val("")
                
                $('#end-date-'+ID).prop('disabled', true)
                $('#end-date-'+ID).val("")
                
                $("#init-"+ID).prop('disabled', true)
                $("#init-"+ID).prop('checked', false)

                $("#init-guaranteed-"+ID).prop('disabled', true)
                $("#init-guaranteed-"+ID).prop('checked', false)
                
                $("#checkbox-end-"+ID).prop('disabled', true)
                $("#checkbox-end-"+ID).prop('checked', false)
                
                $("#minute-before-"+ID).prop('disabled', true)
                $("#minute-before-"+ID).val(0)
                
            }
            
            else if ($('#check-init-date-'+ID).is(':checked')){
                
                $('#init-date-'+ID).prop('disabled', false)
                
                $('#end-date-'+ID).prop('disabled', true)
                $('#end-date-'+ID).val("")
                
                $("#init-"+ID).prop('disabled', false)

                $("#init-guaranteed-"+ID).prop('disabled', false)

                $("#checkbox-end-"+ID).prop('disabled', true)
                $("#checkbox-end-"+ID).prop('checked', false)
                
                $("#minute-before-"+ID).prop('disabled', false)
                
            }
            else{
            
                $('#init-date-'+ID).prop('disabled', false)
                
                $('#end-date-'+ID).prop('disabled', false)
                
                $("#init-"+ID).prop('disabled', false)
                $("#init-guaranteed-"+ID).prop('disabled', false)
                
                $("#checkbox-end-"+ID).prop('disabled', false)
                
                $("#minute-before-"+ID).prop('disabled', false)

            }
        });


        $("#checkbox-end-"+ID).click(function() {
            if($("#checkbox-end-"+ID).is(':checked')){
                $('#end-date-'+ID).val("")
            }
        });

        $("#init-"+ID).click(function() {
            if($("#init-"+ID).is(':checked')){
                $('#init-date-'+ID).val("")
            }else{

                $('#minute-before-'+ID).val(0)
            }
        });



        $('#types-list-'+ID).click(function(){
            if($(this).val()=='all'){
                $('#types-list-'+ID+' option').prop('selected', true)
            }
        });

        $('#get-types-'+ID).click(function(){
                
            $(this).hover(function(){
                $(this).css('cursor','wait');
                
            });
            
            var paramsTypes = {"id": ID,
            "parameters": [
                {"api": $('#api-'+ID).val()
                }
            ]};

            var formDataTypes = new FormData();

            formDataTypes.append('jsonParamsTypes', JSON.stringify(paramsTypes))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_types_segex/',
                data: formDataTypes,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    $('#types-list-'+ID).empty()
                    $('#types-list-'+ID).append('<option value="all">'+gettext('ALL')+'</option>')
                    
                    $('#get-types-'+ID).hover(function(){
                        $(this).css('cursor','pointer');
                    });

                    get_types = []
                    
                    for(i=0;i<data.length;i++){
                        $('#types-list-'+ID).append('<option value="'+data[i][0]+'">'+data[i][1]+'</option>')
                        get_types.push([data[i][0], data[i][1]])
                    };
                },
                error: function(){
                    $('#get-types-'+ID).hover(function(){
                        $(this).css('cursor','pointer');
                    });
                }
            })
        });
        
        icon.on("click", function(){

            $('#dialog-input-segex-'+ID).modal('show')

            if ($('#check-no-date-'+ID).is(':checked')){
                
                $('#init-date-'+ID).prop('disabled', true)
                $('#init-date-'+ID).val("")
                
                $('#end-date-'+ID).prop('disabled', true)
                $('#end-date-'+ID).val("")
                
                $("#init-"+ID).prop('disabled', true)
                $("#init-"+ID).prop('checked', false)

                $("#init-guaranteed-"+ID).prop('disabled', true)
                $("#init-guaranteed-"+ID).prop('checked', false)
                
                $("#checkbox-end-"+ID).prop('disabled', true)
                $("#checkbox-end-"+ID).prop('checked', false)
                
                $("#minute-before-"+ID).prop('disabled', true)
                $("#minute-before-"+ID).val(0)
                
            }
            
            else if ($('#check-init-date-'+ID).is(':checked')){
                
                $('#init-date-'+ID).prop('disabled', false)
                
                $('#end-date-'+ID).prop('disabled', true)
                $('#end-date-'+ID).val("")
                
                $("#init-"+ID).prop('disabled', false)

                $("#init-guaranteed-"+ID).prop('disabled', false)

                $("#checkbox-end-"+ID).prop('disabled', true)
                $("#checkbox-end-"+ID).prop('checked', false)
                
                $("#minute-before-"+ID).prop('disabled', false)

                
            }
            else if ($('#check-init-end-date-'+ID).is(':checked')){
            
                $('#init-date-'+ID).prop('disabled', false)
                
                $('#end-date-'+ID).prop('disabled', false)
                
                $("#init-"+ID).prop('disabled', false)
                $("#init-guaranteed-"+ID).prop('disabled', false)
                
                $("#checkbox-end-"+ID).prop('disabled', false)
                
                $("#minute-before-"+ID).prop('disabled', false)

            }
        });

        $('#input-segex-accept-'+ID).click(function() {

            if($("#checkbox-end-"+ID).is(':checked')){
                $("#checkbox-end-"+ID).val("true")
                
            }else{
                $("#checkbox-end-"+ID).val("")
            };



            if (typeof get_types === 'undefined'){
                get_types = []
                $("#types-list-"+ID+" option").each(function()

                    {  
    
                        if ($(this).val() != 'all'){
                            get_types.push([$(this).val(), $(this).text()])
                        }
                        
                    }
                );

            }

           if ($('input:radio[name="init-segex-'+ID+'"]:checked').val()=== undefined){
                init_date = 'False'
           }else{
                init_date = $('input:radio[name="init-segex-'+ID+'"]:checked').val()
           }

            var paramsSegex= {"id": ID,
            "parameters": [
                {   
                    "get_types-list": get_types,
                    "api": $('#api-'+ID).val(),
                    "types-list": $('#types-list-'+ID).val(),
                    "minute-before": $('#minute-before-'+ID).val(),
                    "init-date": $('#init-date-'+ID).val(),
                    "end-date": $('#end-date-'+ID).val(),
                    "checkbox-end": $("#checkbox-end-"+ID).val(),
                    "init-segex":init_date,
                    "date-segex":$('input:radio[name="date-segex-'+ID+'"]:checked').val()
                }
            ]};

            data = ['TipoGeorreferencia', 'IdGeorreferencia', 'Operacion', 'Descripcion', 'Observaciones', 'Latitud', 'Longitud', 'TipoReferenciaCatastral', 
                    'ReferenciaCatastral', 'IneMunicipioDireccion', 'ViaDireccion', 'NumeroViaDireccion', 'RestoDireccion',
                    'CodigoExpediente', 'TituloExpediente', 'UrlExpediente', 'EstadoExpediente', 'DescripcionEstadoExpediente',
                    'EstadoFinalizadoExpediente', 'DescripcionEstadoFinalizadoExpediente', 'ProcedimientoExpediente',
                    'TramitadorExpediente', 'FechaCreacionExpediente', 'FechaInicioExpediente', 'FechaFinalizacionExpediente']

            paramsSegex['schema'] = data
            paramsSegex['parameters'][0]['schema'] = data
            
            passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
            
            isAlreadyInCanvas(jsonParams, paramsSegex, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#1a9a6c')
            
            $('#dialog-input-segex-'+ID).modal('hide')
        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text:gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	     var output= label.createPort("output");
	     
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
	     }
         
         listLabel.push([this.id, [], [output.name]])
         
         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// INPUT ENTERAPI ////
function loadEnterApiLastDownload(ID){
    var paramsEnterApi = {
        "id": ID,
        "parameters": [{
            "api": $('#api-'+ID).val(),
            "epigrafe": $('#epigrafe-'+ID).val(),
            "id_ws": $('#etl_id').val()
        }]
    };
    var formData = new FormData();
    formData.append('jsonParamsEnterApi', JSON.stringify(paramsEnterApi));

    $.ajax({
        type: 'POST',
        url: '/gvsigonline/etl/etl_enterapi_last_download/',
        data: formData,
        beforeSend:function(xhr){
            xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
        },
        cache: false,
        contentType: false,
        processData: false,
        success: function (data) {
            if (data && data.last_download){
                $('#modificado-desde-'+ID).val(data.last_download)
            } else {
                $('#modificado-desde-'+ID).val("")
            }
        }
    });
}

input_EnterApi = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_EnterApi",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text:"EnterApi",
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
       
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-input-enterapi-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('EnterApi'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+

                            '<div>'+
                                '<label form="db" class="col-form-label">'+gettext('API Connection:')+'</label>'+
                                '<select id="api-'+ID+'" class="form-control"></select>'+
                            '</div>'+

                            '<div style="margin-top:20px">'+
                                '<label class="col-form-label">'+gettext('Epigraph:')+'</label>'+
                                '<select id="epigrafe-'+ID+'" class="form-control">'+
                                    '<option value="inmuebles">'+gettext('Real estate')+'</option>'+
                                '</select>'+
                            '</div>'+

                            '<div style="margin-top:20px">'+
                                '<label class="col-form-label" style="margin-bottom:4px;">'+gettext('Choose date')+'</label>'+
                                '<div>'+
                                    '<input type="radio" name="date-enterapi-'+ID+'" id="check-no-date-'+ID+'" value="check-no-date" checked>'+
                                    '<label for="check-no-date-'+ID+'" style="display:inline;margin-left:6px;margin-bottom:0;">'+gettext('No date, download all')+'</label>'+
                                    '<br>'+
                                    '<input type="radio" name="date-enterapi-'+ID+'" id="check-init-date-'+ID+'" value="check-init-date">'+
                                    '<label for="check-init-date-'+ID+'" style="display:inline;margin-left:6px;margin-bottom:0;">'+gettext('From an initial date')+':</label>'+
                                    '<input type="date" class="form-control" id="modificado-desde-'+ID+'" name="modificado-desde" disabled style="display:inline-block;width:auto;margin-left:8px;vertical-align:middle;"/>'+
                                '</div>'+
                            '</div>'+

                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-enterapi-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        var context = this

        for(i=0;i<dbc.length;i++){
            if(dbc[i].type == 'sgarexws'){
                $('#api-'+ID).append(
                    '<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>'
                );
            }
        };

        $('input:radio[name="date-enterapi-'+ID+'"]').change(function(){
            if ($('#check-no-date-'+ID).is(':checked')){
                $('#modificado-desde-'+ID).prop('disabled', true)
                $('#modificado-desde-'+ID).val("")
            } else {
                $('#modificado-desde-'+ID).prop('disabled', false)
                loadEnterApiLastDownload(ID)
            }
        });

        $('#api-'+ID+', #epigrafe-'+ID).change(function(){
            if ($('#check-init-date-'+ID).is(':checked')){
                loadEnterApiLastDownload(ID)
            }
        });

        icon.on("click", function(){

            for(var k=0;k<jsonParams.length;k++){
                if(jsonParams[k]['id'] == ID && jsonParams[k]['parameters'] && jsonParams[k]['parameters'][0]['api']){
                    $('#api-'+ID).val(jsonParams[k]['parameters'][0]['api'])
                    if(jsonParams[k]['parameters'][0]['epigrafe']){
                        $('#epigrafe-'+ID).val(jsonParams[k]['parameters'][0]['epigrafe'])
                    }
                    if(jsonParams[k]['parameters'][0]['date-enterapi']){
                        $('input:radio[name="date-enterapi-'+ID+'"][value="'+jsonParams[k]['parameters'][0]['date-enterapi']+'"]').prop('checked', true)
                    }
                    break
                }
            }

            $('#dialog-input-enterapi-'+ID).modal('show')

            if ($('#check-no-date-'+ID).is(':checked')){
                $('#modificado-desde-'+ID).prop('disabled', true)
                $('#modificado-desde-'+ID).val("")
            } else {
                $('#modificado-desde-'+ID).prop('disabled', false)
                loadEnterApiLastDownload(ID)
            }
        });

        $('#input-enterapi-accept-'+ID).click(function() {

            var paramsEnterApi= {"id": ID,
            "parameters": [
                {   
                    "api": $('#api-'+ID).val(),
                    "epigrafe": $('#epigrafe-'+ID).val(),
                    "incluir_bajas": 'true',
                    "modificado-desde": $('#modificado-desde-'+ID).val(),
                    "date-enterapi": $('input:radio[name="date-enterapi-'+ID+'"]:checked').val()
                }
            ]};

            data = ['num_invent', 'denominaci', 'descripcio', 'direccion', 'superficie',
                    'registro', 'refcat', 'fecha_alta', 'fecha_baja', 'estado', 'url']

            paramsEnterApi['schema'] = data
            paramsEnterApi['parameters'][0]['schema'] = data
            
            passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
            
            isAlreadyInCanvas(jsonParams, paramsEnterApi, ID)

            icon.setColor('#1a9a6c')
            
            $('#dialog-input-enterapi-'+ID).modal('hide')
        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text:gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	     var output= label.createPort("output");
	     
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
	     }
         
         listLabel.push([this.id, [], [output.name]])
         
         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// INPUT CSV ////
input_Csv = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_Csv",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text:"CSV", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
       
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)


        $('#canvas-parent').append('<div id="dialog-input-csv-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('CSV'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-3">'+
                                    '<label class="col-form-label">'+gettext('Choose csv/txt file:')+'</label><br>'+
                                    '<a href="#" id="select-file-button-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-folder-open margin-r-5"></i>'+gettext('Select file')+'</a>'+
                                '</div>'+
                                '<div class="col-md-7">'+
                                    '<label class="col-form-label">'+gettext('Path:')+'</label>'+
                                    '<input type="text" id="csv-file-'+ID+'" name="file" class="form-control">'+
                                '</div>'+
                                '<div class="col-md-2">'+
                                    '<label class="col-form-label">'+gettext('Separator:')+'</label>'+
                                    '<select class="form-control" id="separator-'+ID+'">'+
                                        '<option value=";"> ; </option>'+
                                        '<option value=","> , </option>'+
                                    '</select>'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Skip header:')+'</label>'+
                                    '<input type="number" id="header-'+ID+'" value=0 min="0" class="form-control">'+
                                    '<label class="col-form-label">'+gettext('Encoding:')+'</label>'+
                                    '<select id="encode-'+ID+'" class="form-control">'+
                                        '<option value="UTF-8">UTF-8</option>'+
                                        '<option value="WINDOWS-1252">WINDOWS-1252 (LATIN1)</option>'+
                                        '<option value="ISO-8859-15">ISO-8859-15</option>'+
                                        '<option value="CP850">CP850 (MS-DOS)</option>'+
                                    '</select>'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Schema options:')+'</label>'+
                                    '<div class="form-check">'+
                                        '<input type="radio" id="has-schema-'+ID+'" name="schema-option-'+ID+'" class="form-check-input" value="has-schema" checked="checked">'+
                                        '<label for="has-schema" class="form-check-label">'+gettext('File has schema')+'</label>'+
                                    '</div>'+
                                    '<div class="form-check">'+
                                        '<input type="radio" id="no-schema-'+ID+'" name="schema-option-'+ID+'" class="form-check-input" value="no-schema">'+
                                        '<label for="no-schema" class="form-check-label">'+gettext('File has not schema')+'</label>'+
                                    '</div>'+
                                '</div>'+
                            '</div>'+
                            '<div style="margin-top:10px;margin-bottom:6px">'+
                                '<label class="col-form-label" id ="advanced-param-'+ID+'" style="cursor:pointer">'+gettext('Advanced Parameters')+'</label>'+
                            '</div>'+
                            '<div id ="more-options-'+ID+'">'+
                                '<div class="row" style="margin-top:8px">'+
                                    '<div class="col-md-4">'+
                                        '<label class="col-form-label">'+gettext('Reading options:')+'</label>'+
                                        '<div class="form-check">'+
                                            '<input type="radio" id="single-'+ID+'" name="reading-'+ID+'" class="form-check-input" value="single" checked="checked">'+
                                            '<label for="single" class="form-check-label">'+gettext('Single csv/txt file')+'</label>'+
                                        '</div>'+
                                        '<div class="form-check">'+
                                            '<input type="radio" id="multiple-'+ID+'" name="reading-'+ID+'" class="form-check-input" value="multiple">'+
                                            '<label for="multiple" class="form-check-label">'+gettext('All files in a folder')+'</label>'+
                                        '</div>'+
                                    '</div>'+
                                    '<div class="col-md-8" style="padding-top:20px">'+
                                        '<input type="checkbox" name="checkbox-csv" id="move-'+ID+'"/>'+
                                        '<label for="move-'+ID+'">'+gettext('Do you want to (re)-move the files after the process is over?')+'</label>'+
                                    '</div>'+
                                '</div>'+
                                '<div class="row" style="margin-top:8px">'+
                                    '<div class="col-md-3">'+
                                        '<label class="col-form-label">'+gettext('Choose path:')+'</label><br>'+
                                        '<a href="#" id="select-folder-button-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-folder-open margin-r-5"></i>'+gettext('Select folder')+'</a>'+
                                    '</div>'+
                                    '<div class="col-md-9">'+
                                        '<label class="col-form-label">'+gettext('Path:')+'</label>'+
                                        '<input type="text" id="folder-'+ID+'" name="folder" class="form-control" placeholder="'+gettext('For removing files leave this input empty')+'">'+
                                    '</div>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-csv-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        $("#advanced-param-"+ID).click(function(){
            $("#more-options-"+ID).slideToggle("slow");
        });

        var context = this

        $("#move-"+ID).change(function() {
            if($("#move-"+ID).is(':checked')){
                $("#select-folder-button-"+ID).attr('disabled', false)
                $("#folder-"+ID).attr('disabled', false)
                $("#move-"+ID).val('true')
            }else{
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
                $("#move-"+ID).val('')
            }
        });

        $('input:radio[name="reading-'+ID+'"]').change(function() {

            if($(this).val()=='single'){
                $("#move-"+ID).prop('checked', false)
                $("#move-"+ID).attr('disabled', true)
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
            }else{
                $("#move-"+ID).attr('disabled', false)

            }

        })

        getPathFile('csv', ID)

        icon.on("click", function(){

            $('#select-file-button-'+ID).click(function (e) {
                if ($('input:radio[name="reading-'+ID+'"]:checked').val()=='single'){
                    window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");

                    getPathFile('csv', ID)
                }else{
                    window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");

                    getPathFile('csv/', ID)
                }
            });

            $('#select-folder-button-'+ID).click(function (e) {
                window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");

                getPathFile('folder', ID)
            });

            if ($('input:radio[name="reading-'+ID+'"]:checked').val()=='single'){
                $("#move-"+ID).prop('checked', false)
                $("#move-"+ID).attr('disabled', true)
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
                $("#more-options-"+ID).slideUp("slow");
            }

            if($("#move-"+ID).is(':checked')){
                $("#select-folder-button-"+ID).attr('disabled', false)
                $("#folder-"+ID).attr('disabled', false)
                $("#move-"+ID).val('true')
            }else{
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
                $("#move-"+ID).val('')
            }

            $('#dialog-input-csv-'+ID).modal('show')

        });

        $('#input-csv-accept-'+ID).click(function() {

            var paramsCSV = {"id": ID,
            "parameters": [
                {"csv-file": $('#csv-file-'+ID).val(),
                "separator": $('#separator-'+ID).val(),
                "encode": $('#encode-'+ID).val(),
                "header": $('#header-'+ID).val(),
                "schema-option": $('input:radio[name="schema-option-'+ID+'"]:checked').val(),
                "reading": $('input:radio[name="reading-'+ID+'"]:checked').val(),
                "move": $('#move-'+ID).val(),
                "folder": $('#folder-'+ID).val()}
            ]}

            var formDataSchemaCSV = new FormData();

            formDataSchemaCSV.append('jsonParamsCSV', JSON.stringify(paramsCSV))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_csv/',
                data: formDataSchemaCSV,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    paramsCSV['schema'] = data
                    isAlreadyInCanvas(jsonParams, paramsCSV, ID)
                    
                    passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
                    }
                })
    
            isAlreadyInCanvas(jsonParams, paramsCSV, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#1a9a6c')
            
            $('#dialog-input-csv-'+ID).modal('hide')
        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text:gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	     var output= label.createPort("output");
	     
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
	     }
         
         listLabel.push([this.id, [], [output.name]])
         
         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// INPUT JSON ////
input_Json = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_Json",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text:"JSON", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
       
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)


        $('#canvas-parent').append('<div id="dialog-input-json-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('JSON'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-3">'+
                                    '<label class="col-form-label">'+gettext('Choose JSON file')+': </label><br>'+
                                    '<a href="#" id="select-file-button-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-folder-open margin-r-5"></i>'+gettext('Select file')+'</a>'+
                                '</div>'+
                                '<div class="col-md-9">'+
                                    '<label class="col-form-label">'+gettext('Path:')+'</label>'+
                                    '<input type="text" id="json-file-'+ID+'" name="file" class="form-control">'+
                                '</div>'+
                            '</div>'+
                            '<div>'+
                                '<input type="checkbox" name="checkbox-json" id="api-rest-'+ID+'"/>'+
                                '<label for="checkbox">'+gettext('Do you want to load JSON data from an API REST?')+'</label>'+											
                            '</div>'+
                            '<div class="more-options-'+ID+'">'+
                                '<label class="col-form-label" >'+gettext('URL:')+'</label>'+
                                '<input type="text" id="url-'+ID+'" name="url" class="form-control"></input>'+
                            '</div>'+
                            // Opcional: sin marcar solo se leen los atributos, como siempre
                            '<div style="margin-top:8px">'+
                                '<input type="checkbox" id="geometry-'+ID+'"/> '+
                                '<label for="geometry-'+ID+'" title="'+gettext('Saves the geometry of each element in wkb_geometry, with its coordinate system. Unchecked, only the attributes are read.')+'">'+gettext('Read the geometry too (GeoJSON or ArcGIS)')+'</label>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-json-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')


        
        $("#api-rest-"+ID).change(function() {
            if($("#api-rest-"+ID).is(':checked')){
                $(".more-options-"+ID).slideDown("slow")
                $("#api-rest-"+ID).val("true")
                $("#json-file-"+ID).prop( "disabled", true );
                $("#select-file-button-"+ID).prop( "disabled", true );
            }else{
                $(".more-options-"+ID).slideUp("slow")
                $("#api-rest-"+ID).val("")
                $( "#json-file-"+ID ).prop( "disabled", false );
                $("#select-file-button-"+ID).prop( "disabled", false );
            }
        });

        getPathFile('json', ID)

        var context = this

        icon.on("click", function(){

            if($("#api-rest-"+ID).is(':checked')){
                $(".more-options-"+ID).slideDown("slow")
                $("#api-rest-"+ID).val("true")
                $( "#json-file-"+ID ).prop( "disabled", true );
                $( "#select-file-button-"+ID ).prop( "disabled", true );
            }else{
                $(".more-options-"+ID).slideUp("slow")
                $("#api-rest-"+ID).val("")
                $( "#json-file-"+ID ).prop( "disabled", false );
                $( "#select-file-button-"+ID ).prop( "disabled", false );
            };

            $('#dialog-input-json-'+ID).modal('show')

        });

        $('#input-json-accept-'+ID).click(function() {

            var paramsJSON = {"id": ID,
            "parameters": [
                {"json-file": $('#json-file-'+ID).val(),
                "api-rest": $("#api-rest-"+ID).val(),
                "url": $('#url-'+ID).val(),
                "geometry": $('#geometry-'+ID).is(':checked'),
                }
            ]}

            var formDataSchemaJSON = new FormData();

            formDataSchemaJSON.append('jsonParamsJSON', JSON.stringify(paramsJSON))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_json/',
                data: formDataSchemaJSON,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    paramsJSON['schema'] = data
                    isAlreadyInCanvas(jsonParams, paramsJSON, ID)
                    
                    passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
                    }
                })
    
            isAlreadyInCanvas(jsonParams, paramsJSON, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#1a9a6c')
            
            $('#dialog-input-json-'+ID).modal('hide')
        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text:gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	     var output= label.createPort("output");
	     
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
	     }
         
         listLabel.push([this.id, [], [output.name]])
         
         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});


//// INPUT PADRON ALBACETE ////
input_PadronAlbacete = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_PadronAlbacete",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text:"Padrón Albacete", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
       
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)


        $('#canvas-parent').append('<div id="dialog-input-padron-alba-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', 'Padrón Albacete')+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Service')+'</label>'+
                                    '<select class="form-control" id="service-'+ID+'">'+
                                        '<option value="PRO">'+gettext('Production')+'</option>'+
                                        '<option value="PRE">'+gettext('Pre-production')+'</option>'+
                                    '</select>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-padron-alba-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        var context = this

        icon.on("click", function(){

            $('#dialog-input-padron-alba-'+ID).modal('show')

        });

        $('#input-padron-alba-accept-'+ID).click(function() {

            var paramsJSON = {"id": ID,
            "parameters": [
                {"service": $('#service-'+ID).val()
                }
            ]}

            var formDataSchemaJSON = new FormData();

            formDataSchemaJSON.append('jsonParamsJSON', JSON.stringify(paramsJSON))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_padron_alba/',
                data: formDataSchemaJSON,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    paramsJSON['schema'] = data
                    isAlreadyInCanvas(jsonParams, paramsJSON, ID)
                    
                    passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
                    }
                })
    
            isAlreadyInCanvas(jsonParams, paramsJSON, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#1a9a6c')
            
            $('#dialog-input-padron-alba-'+ID).modal('hide')
        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text:gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	     var output= label.createPort("output");
	     
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
	     }
         
         listLabel.push([this.id, [], [output.name]])
         
         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});



//// INPUT PADRON ATM ////
input_PadronAtm = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_PadronAtm",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text:"Padrón ATM", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
       
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)


        $('#canvas-parent').append('<div id="dialog-input-padron-atm-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', 'Padrón ATM')+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label form="db" class="col-form-label">'+gettext('API Connection:')+'</label>'+
                                '<select id="api-'+ID+'" class="form-control"></select>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-padron-atm-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        var context = this

        for(i=0;i<dbc.length;i++){

            if(dbc[i].type == 'padron-atm'){
                $('#api-'+ID).append(
                    '<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>'
                );
            }
        };

        icon.on("click", function(){

            $('#dialog-input-padron-atm-'+ID).modal('show')

        });

        $('#input-padron-atm-accept-'+ID).click(function() {

            var paramsJSON = {"id": ID,
            "parameters": [
                {"api": $('#api-'+ID).val()
                }
            ]}

            var formData = new FormData();

            formData.append('jsonParams', JSON.stringify(paramsJSON))

            $("#canvas-parent").css('cursor','wait');
            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_padron_atm/',
                data: formData,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    paramsJSON['schema'] = data
                    paramsJSON['parameters'][0]['schema'] = data
                    
                    passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
                    
                    isAlreadyInCanvas(jsonParams, paramsJSON, ID)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

                    icon.setColor('#1a9a6c')
                    
                    $('#dialog-input-padron-atm-'+ID).modal('hide')

                    $("#canvas-parent").css('cursor','default');
                }
            })
        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text:gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	     var output= label.createPort("output");
	     
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
	     }
         
         listLabel.push([this.id, [], [output.name]])
         
         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});


//// INPUT EXCEL ////

input_Excel = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_Excel",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3, width:1},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text:"Excel", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });

        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-input-excel-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('Excel'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-3">'+
                                    '<label class="col-form-label">'+gettext('Choose path:')+'</label><br>'+
                                    '<a href="#" id="select-file-button-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-folder-open margin-r-5"></i>'+gettext('Select path')+'</a>'+
                                '</div>'+
                                '<div class="col-md-9">'+
                                    '<label class="col-form-label">'+gettext('Path:')+'</label>'+
                                    '<input type="text" id="excel-file-'+ID+'" name="file" class="form-control">'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-3">'+
                                    '<label class="col-form-label">'+gettext('Load sheets')+':</label><br>'+
                                    '<a href="#" id="get-sheets-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-file-excel-o margin-r-5"></i>'+gettext('Load sheets')+'</a>'+
                                '</div>'+
                                '<div class="col-md-9">'+
                                    '<label class="col-form-label">'+gettext('Sheet:')+'</label>'+
                                    '<select class="form-control" id="sheet-name-'+ID+'"> </select>'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Attribute columns:')+'</label>'+
                                    '<input id="usecols-'+ID+'" type="text" class="form-control" placeholder="A:H">'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Skip header:')+'</label>'+
                                    '<input type="number" id="header-'+ID+'" value=0 min="0" class="form-control">'+
                                '</div>'+
                            '</div>'+
                            '<div style="margin-top:10px;margin-bottom:6px">'+
                                '<label class="col-form-label" id ="advanced-param-'+ID+'" style="cursor:pointer">'+gettext('Advanced Parameters')+'</label>'+
                            '</div>'+
                            '<div id ="more-options-'+ID+'">'+
                                '<div class="row" style="margin-top:8px">'+
                                    '<div class="col-md-4">'+
                                        '<label class="col-form-label">'+gettext('Reading options:')+'</label>'+
                                        '<div class="form-check">'+
                                            '<input type="radio" id="single-'+ID+'" name="reading-'+ID+'" class="form-check-input" value="single" checked="checked">'+
                                            '<label for="single" class="form-check-label">'+gettext('Single excel file')+'</label>'+
                                        '</div>'+
                                        '<div class="form-check">'+
                                            '<input type="radio" id="multiple-'+ID+'" name="reading-'+ID+'" class="form-check-input" value="multiple">'+
                                            '<label for="multiple" class="form-check-label">'+gettext('All files in a folder')+'</label>'+
                                        '</div>'+
                                    '</div>'+
                                    '<div class="col-md-8" style="padding-top:20px">'+
                                        '<input type="checkbox" name="checkbox-excel" id="move-'+ID+'"/>'+
                                        '<label for="move-'+ID+'">'+gettext('Do you want to (re)-move the files after the process is over?')+'</label>'+
                                    '</div>'+
                                '</div>'+
                                '<div class="row" style="margin-top:8px">'+
                                    '<div class="col-md-3">'+
                                        '<label class="col-form-label">'+gettext('Choose path:')+'</label><br>'+
                                        '<a href="#" id="select-folder-button-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-folder-open margin-r-5"></i>'+gettext('Select folder')+'</a>'+
                                    '</div>'+
                                    '<div class="col-md-9">'+
                                        '<label class="col-form-label">'+gettext('Path:')+'</label>'+
                                        '<input type="text" id="folder-'+ID+'" name="folder" class="form-control" placeholder="'+gettext('For removing files leave this input empty')+'">'+
                                    '</div>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-excel-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>') 

        $("#advanced-param-"+ID).click(function(){
            $("#more-options-"+ID).slideToggle("slow");
        });

        var context = this

        $("#move-"+ID).change(function() {
            if($("#move-"+ID).is(':checked')){
                $("#select-folder-button-"+ID).attr('disabled', false)
                $("#folder-"+ID).attr('disabled', false)
                $("#move-"+ID).val('true')
            }else{
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
                $("#move-"+ID).val('')
            }
        });

        $('input:radio[name="reading-'+ID+'"]').change(function() {

            if($(this).val()=='single'){
                $("#move-"+ID).prop('checked', false)
                $("#move-"+ID).attr('disabled', true)
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
            }else{
                $("#move-"+ID).attr('disabled', false)

            }

        })

        icon.on("click", function(){

            $('#select-file-button-'+ID).click(function (e) {
                if ($('input:radio[name="reading-'+ID+'"]:checked').val()=='single'){
                    window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");

                    getPathFile('excel', ID)
                }else{
                    window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");

                    getPathFile('excel/', ID)
                }
            });

            $('#select-folder-button-'+ID).click(function (e) {
                window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");

                getPathFile('folder', ID)
            });

            if ($('input:radio[name="reading-'+ID+'"]:checked').val()=='single'){
                $("#move-"+ID).prop('checked', false)
                $("#move-"+ID).attr('disabled', true)
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
                $("#more-options-"+ID).slideUp("slow");
            }

            if($("#move-"+ID).is(':checked')){
                $("#select-folder-button-"+ID).attr('disabled', false)
                $("#folder-"+ID).attr('disabled', false)
                $("#move-"+ID).val('true')
            }else{
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
                $("#move-"+ID).val('')
            }



            $('#dialog-input-excel-'+ID).modal('show')

        });

        $('#get-sheets-'+ID).on("click", function(){
                                
            var formDataSheetExcel = new FormData();

            formDataSheetExcel.append('file', $('#excel-file-'+ID).val())
            formDataSheetExcel.append('reading', $('input:radio[name="reading-'+ID+'"]:checked').val())

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_sheet_excel/',
                data: formDataSheetExcel,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    $('#sheet-name-'+ID).empty()
                    get_ = []

                    for (i = 0; i < data.length; i++){
                        $('#sheet-name-'+ID).append('<option>'+data[i]+'</option>')
                        get_.push(data[i])

                    }
                }
            })
        });

        $('#input-excel-accept-'+ID).click(function() {

            var excelPath = $('#excel-file-'+ID).val();
            var sheetName = $('#sheet-name-'+ID).val();

            if (!excelPath) {
                alert(gettext('Please select an Excel file path.'));
                return;
            }
            if (!sheetName) {
                alert(gettext('Please load sheets and select a sheet before accepting.'));
                return;
            }

            if (typeof get_ === 'undefined'){
                get_ = []
                $("#sheet-name-"+ID+" option").each(function()
                    {
                        get_.push($(this).val())
                    });
            }
            
            var paramsExcel = {"id": ID,
            "parameters": [
                { "get_sheet-name":  get_ ,
                "excel-file": excelPath,
                "sheet-name": sheetName,
                "usecols": $('#usecols-'+ID).val(),
                "header": $('#header-'+ID).val(),
                "reading": $('input:radio[name="reading-'+ID+'"]:checked').val(),
                "move": $('#move-'+ID).val(),
                "folder": $('#folder-'+ID).val()
                }
            ]}

            var formDataSchemaExcel = new FormData();
            
            formDataSchemaExcel.append('jsonParamsExcel', JSON.stringify(paramsExcel))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_excel/',
                data: formDataSchemaExcel,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    paramsExcel['schema'] = data
                    isAlreadyInCanvas(jsonParams, paramsExcel, ID)
                    passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
                    icon.setColor('#1a9a6c')
                    $('#dialog-input-excel-'+ID).modal('hide')
                },
                error: function (xhr) {
                    var msg = gettext('Could not read Excel schema. Check the file, sheet and columns.');
                    try {
                        var err = JSON.parse(xhr.responseText);
                        if (err && err.error) {
                            msg = err.error;
                        }
                    } catch (e) {}
                    alert(msg);
                }
            })
        })
    },
    
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text: gettext('Input'),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
	   	     resizeable:true
	   	 });

	     var output= label.createPort("output");
         
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
         }
         
         listLabel.push([this.id, [], [output.name]])

         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }

});


//// INPUT SHAREPOINT ////

input_Sharepoint = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_Sharepoint",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3, width:1},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text:"SharePoint", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });

        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-input-sharepoint-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog modal-lg" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', 'SharePoint')+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('SharePoint Connection:')+'</label>'+
                                    '<select id="api-sharepoint-'+ID+'" class="form-control"></select>'+
                                '</div>'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Document Library:')+'</label>'+
                                    '<div class="input-group">'+
                                        '<select id="drive-sharepoint-'+ID+'" class="form-control"></select>'+
                                        '<span class="input-group-btn">'+
                                            '<a href="#" id="get-drives-'+ID+'" class="btn btn-default"><i class="fa fa-refresh"></i></a>'+
                                        '</span>'+
                                    '</div>'+
                                '</div>'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('File format:')+'</label>'+
                                    '<select id="format-sharepoint-'+ID+'" class="form-control">'+
                                        '<option value="excel">Excel (.xls, .xlsx)</option>'+
                                        '<!-- Future formats: -->'+
                                        '<!-- <option value="csv">CSV (.csv)</option> -->'+
                                        '<!-- <option value="json">JSON (.json)</option> -->'+
                                    '</select>'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:10px;">'+
                                '<div class="col-md-12">'+
                                    '<label class="col-form-label">'+gettext('Browse files:')+'  <small class="text-muted">('+gettext('Click to select/deselect multiple files')+')</small></label>'+
                                    '<div class="panel panel-default" style="max-height:250px; overflow-y:auto;">'+
                                        '<div class="panel-body" id="sharepoint-browser-'+ID+'">'+
                                            '<p class="text-muted">'+gettext('Select a connection and library, then click refresh.')+'</p>'+
                                        '</div>'+
                                    '</div>'+
                                    '<div class="well well-sm" id="selected-files-container-'+ID+'" style="margin-top:5px; max-height:100px; overflow-y:auto;">'+
                                        '<label class="col-form-label" style="margin-bottom:5px;"><i class="fa fa-check-square-o"></i> '+gettext('Selected files:')+'</label>'+
                                        '<div id="selected-files-list-'+ID+'">'+
                                            '<span class="text-muted">'+gettext('No files selected')+'</span>'+
                                        '</div>'+
                                    '</div>'+
                                '</div>'+
                            '</div>'+
                            '<!-- Excel format parameters -->'+
                            '<div id="format-params-excel-'+ID+'" class="format-params-sharepoint">'+
                                '<div class="row" style="margin-top:10px;">'+
                                    '<div class="col-md-4">'+
                                        '<label class="col-form-label">'+gettext('Load sheets:')+'</label><br>'+
                                        '<a href="#" id="get-sheets-sharepoint-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-file-excel-o margin-r-5"></i>'+gettext('Load sheets')+'</a>'+
                                    '</div>'+
                                    '<div class="col-md-8">'+
                                        '<label class="col-form-label">'+gettext('Sheet:')+'</label>'+
                                        '<select class="form-control" id="sheet-name-sharepoint-'+ID+'"></select>'+
                                    '</div>'+
                                '</div>'+
                                '<div class="row" style="margin-top:10px;">'+
                                    '<div class="col-md-6">'+
                                        '<label class="col-form-label">'+gettext('Attribute columns:')+'</label>'+
                                        '<input id="usecols-sharepoint-'+ID+'" type="text" class="form-control" placeholder="A:H">'+
                                    '</div>'+
                                    '<div class="col-md-6">'+
                                        '<label class="col-form-label">'+gettext('Skip header:')+'</label>'+
                                        '<input type="number" id="header-sharepoint-'+ID+'" value="0" min="0" class="form-control">'+
                                    '</div>'+
                                '</div>'+
                            '</div>'+
                            '<!-- Future: CSV format parameters -->'+
                            '<div id="format-params-csv-'+ID+'" class="format-params-sharepoint" style="display:none;">'+
                                '<!-- CSV-specific params will go here -->'+
                            '</div>'+
                            '<!-- Future: JSON format parameters -->'+
                            '<div id="format-params-json-'+ID+'" class="format-params-sharepoint" style="display:none;">'+
                                '<!-- JSON-specific params will go here -->'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-sharepoint-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        var context = this
        var currentPath = ''
        var sharepointSheets = []
        var selectedFiles = []  // Array para archivos seleccionados
        
        // File extensions by format
        var formatExtensions = {
            'excel': ['.xls', '.xlsx'],
            'csv': ['.csv', '.txt'],
            'json': ['.json']
        };
        
        var formatIcons = {
            'excel': 'fa-file-excel-o',
            'csv': 'fa-file-text-o',
            'json': 'fa-file-code-o'
        };
        
        // Get current selected format
        function getSelectedFormat() {
            return $('#format-sharepoint-'+ID).val() || 'excel';
        }
        
        // Update the selected files display
        function updateSelectedFilesDisplay() {
            var container = $('#selected-files-list-'+ID);
            if(selectedFiles.length === 0) {
                container.html('<span class="text-muted">'+gettext('No files selected')+'</span>');
            } else {
                var html = '';
                for(var i=0; i<selectedFiles.length; i++) {
                    var fileName = selectedFiles[i].split('/').pop();
                    html += '<span class="label label-info" style="display:inline-block; margin:2px; padding:5px 8px;">'+
                            '<i class="fa '+formatIcons[getSelectedFormat()]+'"></i> '+fileName+
                            ' <a href="#" class="remove-selected-file" data-path="'+selectedFiles[i]+'" style="color:white; margin-left:5px;"><i class="fa fa-times"></i></a>'+
                            '</span>';
                }
                container.html(html);
                
                // Bind remove click events
                container.find('.remove-selected-file').off('click').on('click', function(e) {
                    e.preventDefault();
                    var pathToRemove = $(this).data('path');
                    selectedFiles = selectedFiles.filter(function(f) { return f !== pathToRemove; });
                    updateSelectedFilesDisplay();
                    updateBrowserSelection();
                });
            }
        }
        
        // Update visual selection state in the browser
        function updateBrowserSelection() {
            $('#sharepoint-browser-'+ID+' .sharepoint-file-link').each(function() {
                var filePath = $(this).data('path');
                if(selectedFiles.indexOf(filePath) >= 0) {
                    $(this).addClass('bg-success').css('font-weight', 'bold');
                } else {
                    $(this).removeClass('bg-success').css('font-weight', 'normal');
                }
            });
        }
        
        // Clear all file selections
        function clearFileSelections() {
            selectedFiles = [];
            sharepointSheets = [];
            $('#sheet-name-sharepoint-'+ID).empty();
            updateSelectedFilesDisplay();
        }
        
        // Show/hide format-specific parameters
        function updateFormatParams(format) {
            $('.format-params-sharepoint').hide();
            $('#format-params-'+format+'-'+ID).show();
            
            // Clear file selection when format changes
            clearFileSelections();
            
            // Reload folder to filter by new format
            if(currentPath !== '' || $('#drive-sharepoint-'+ID).val()) {
                loadSharepointFolder(ID, currentPath);
            }
        }
        
        // Format change handler
        $('#format-sharepoint-'+ID).change(function() {
            updateFormatParams($(this).val());
        });

        // Populate SharePoint connections dropdown
        for(var i=0; i<dbc.length; i++){
            if(dbc[i].type == 'sharepoint'){
                $('#api-sharepoint-'+ID).append('<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>');
            }
        }
        
        // Connection change handler - clear selections
        $('#api-sharepoint-'+ID).change(function() {
            clearFileSelections();
            $('#drive-sharepoint-'+ID).empty();
            $('#sharepoint-browser-'+ID).html('<p class="text-muted">'+gettext('Select a connection and library, then click refresh.')+'</p>');
        });

        // Get drives (document libraries)
        $('#get-drives-'+ID).click(function(e){
            e.preventDefault();
            var apiName = $('#api-sharepoint-'+ID).val();
            if(!apiName) return;
            
            // Clear all selections when refreshing
            clearFileSelections();

            $('#drive-sharepoint-'+ID).empty();
            $('#sharepoint-browser-'+ID).html('<p class="text-muted"><i class="fa fa-spinner fa-spin"></i> '+gettext('Loading...')+'</p>');

            var params = {"parameters": [{"api": apiName}]};
            var formData = new FormData();
            formData.append('jsonParams', JSON.stringify(params));

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_sharepoint_drives/',
                data: formData,
                beforeSend: function(xhr){ xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken')); },
                cache: false, contentType: false, processData: false,
                success: function(data){
                    $('#drive-sharepoint-'+ID).empty();
                    for(var j=0; j<data.length; j++){
                        $('#drive-sharepoint-'+ID).append('<option value="'+data[j].id+'">'+data[j].name+'</option>');
                    }
                    // Load root folder
                    currentPath = '';
                    loadSharepointFolder(ID, currentPath);
                },
                error: function(){
                    $('#sharepoint-browser-'+ID).html('<p class="text-danger">'+gettext('Error loading libraries')+'</p>');
                }
            });
        });

        // Browse folder function
        function loadSharepointFolder(id, folderPath){
            var apiName = $('#api-sharepoint-'+id).val();
            var driveId = $('#drive-sharepoint-'+id).val();
            if(!apiName || !driveId) return;
            
            var selectedFormat = getSelectedFormat();
            var extensions = formatExtensions[selectedFormat] || [];
            var fileIcon = formatIcons[selectedFormat] || 'fa-file-o';

            $('#sharepoint-browser-'+id).html('<p class="text-muted"><i class="fa fa-spinner fa-spin"></i> '+gettext('Loading...')+'</p>');

            var params = {"parameters": [{"api": apiName, "drive-id": driveId, "folder-path": folderPath, "format": selectedFormat}]};
            var formData = new FormData();
            formData.append('jsonParams', JSON.stringify(params));

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_sharepoint_browse/',
                data: formData,
                beforeSend: function(xhr){ xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken')); },
                cache: false, contentType: false, processData: false,
                success: function(data){
                    var html = '<ul class="list-unstyled" style="margin:0;">';
                    
                    // Add back button if not at root
                    if(folderPath){
                        var parentPath = folderPath.split('/').slice(0,-1).join('/');
                        html += '<li><a href="#" class="sharepoint-folder-link" data-path="'+parentPath+'" data-id="'+id+'"><i class="fa fa-level-up"></i> ..</a></li>';
                    }
                    
                    if(data.length === 0){
                        html += '<li class="text-muted" style="padding:5px 0;"><i class="fa fa-info-circle"></i> '+gettext('No files found in this folder')+'</li>';
                    } else {
                        for(var j=0; j<data.length; j++){
                            var item = data[j];
                            if(item.is_folder){
                                var newPath = folderPath ? folderPath + '/' + item.name : item.name;
                                html += '<li><a href="#" class="sharepoint-folder-link" data-path="'+newPath+'" data-id="'+id+'"><i class="fa fa-folder" style="color:#f0ad4e;"></i> '+item.name+'</a></li>';
                            } else {
                                var filePath = folderPath ? folderPath + '/' + item.name : item.name;
                                html += '<li><a href="#" class="sharepoint-file-link" data-path="'+filePath+'" data-id="'+id+'"><i class="fa '+fileIcon+'" style="color:#5cb85c;"></i> '+item.name+'</a></li>';
                            }
                        }
                    }
                    html += '</ul>';
                    
                    $('#sharepoint-browser-'+id).html(html);
                    
                    // Bind click events for folders
                    $('.sharepoint-folder-link[data-id="'+id+'"]').off('click').on('click', function(e){
                        e.preventDefault();
                        currentPath = $(this).data('path');
                        loadSharepointFolder(id, currentPath);
                    });
                    
                    // Bind click events for files (toggle selection)
                    $('.sharepoint-file-link[data-id="'+id+'"]').off('click').on('click', function(e){
                        e.preventDefault();
                        var selectedPath = $(this).data('path');
                        
                        // Toggle selection
                        var index = selectedFiles.indexOf(selectedPath);
                        if(index >= 0) {
                            // Deselect
                            selectedFiles.splice(index, 1);
                        } else {
                            // Select
                            selectedFiles.push(selectedPath);
                        }
                        
                        updateSelectedFilesDisplay();
                        updateBrowserSelection();
                    });
                    
                    // Update visual selection state
                    updateBrowserSelection();
                },
                error: function(){
                    $('#sharepoint-browser-'+id).html('<p class="text-danger">'+gettext('Error loading folder contents')+'</p>');
                }
            });
        }

        // Change drive - reload folder and clear selections
        $('#drive-sharepoint-'+ID).change(function(){
            currentPath = '';
            clearFileSelections();
            loadSharepointFolder(ID, currentPath);
        });

        // Get sheets from ALL selected Excel files (shows common sheets)
        $('#get-sheets-sharepoint-'+ID).click(function(e){
            e.preventDefault();
            var apiName = $('#api-sharepoint-'+ID).val();
            var driveId = $('#drive-sharepoint-'+ID).val();
            
            if(!apiName || !driveId || selectedFiles.length === 0){
                alert(gettext('Please select at least one file first'));
                return;
            }

            $('#sheet-name-sharepoint-'+ID).empty().append('<option>'+gettext('Loading...')+'</option>');

            // Send all selected files to get common sheets
            var params = {"parameters": [{"api": apiName, "drive-id": driveId, "file-paths": selectedFiles}]};
            var formData = new FormData();
            formData.append('jsonParams', JSON.stringify(params));

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_sharepoint_sheets/',
                data: formData,
                beforeSend: function(xhr){ xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken')); },
                cache: false, contentType: false, processData: false,
                success: function(data){
                    $('#sheet-name-sharepoint-'+ID).empty();
                    sharepointSheets = data;
                    if(data.length === 0) {
                        $('#sheet-name-sharepoint-'+ID).append('<option>'+gettext('No common sheets found')+'</option>');
                    } else {
                        for(var j=0; j<data.length; j++){
                            $('#sheet-name-sharepoint-'+ID).append('<option>'+data[j]+'</option>');
                        }
                    }
                },
                error: function(){
                    $('#sheet-name-sharepoint-'+ID).empty().append('<option>'+gettext('Error loading sheets')+'</option>');
                }
            });
        });

        icon.on("click", function(){
            $('#dialog-input-sharepoint-'+ID).modal('show');
        });

        $('#input-sharepoint-accept-'+ID).click(function() {
            var apiName = $('#api-sharepoint-'+ID).val();
            var driveId = $('#drive-sharepoint-'+ID).val();
            var sheetName = $('#sheet-name-sharepoint-'+ID).val();
            
            if(!apiName || !driveId || selectedFiles.length === 0){
                alert(gettext('Please select at least one file'));
                return;
            }

            var selectedFormat = getSelectedFormat();
            
            // Build format-specific parameters
            var formatParams = {};
            
            if(selectedFormat === 'excel') {
                formatParams = {
                    "get_sheet-name": sharepointSheets.length ? sharepointSheets : [sheetName],
                    "sheet-name": sheetName || 0,
                    "usecols": $('#usecols-sharepoint-'+ID).val() || null,
                    "header": $('#header-sharepoint-'+ID).val() || "0"
                };
            }
            // Future: Add CSV params
            // else if(selectedFormat === 'csv') {
            //     formatParams = {
            //         "delimiter": ...,
            //         "encoding": ...,
            //         "header": ...
            //     };
            // }
            // Future: Add JSON params
            // else if(selectedFormat === 'json') {
            //     formatParams = {
            //         "json-path": ...
            //     };
            // }
            
            var paramsSharepoint = {"id": ID,
                "parameters": [Object.assign({
                    "api": apiName,
                    "drive-id": driveId,
                    "file-paths": selectedFiles,  // Array de archivos seleccionados
                    "format": selectedFormat
                }, formatParams)]
            };

            // Get schema
            var formDataSchema = new FormData();
            formDataSchema.append('jsonParams', JSON.stringify(paramsSharepoint));

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_sharepoint/',
                data: formDataSchema,
                beforeSend: function(xhr){ xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken')); },
                cache: false, contentType: false, processData: false,
                success: function(data){
                    paramsSharepoint['schema'] = data;
                    isAlreadyInCanvas(jsonParams, paramsSharepoint, ID)
                    passSchemaToEdgeConnected(ID, listLabel, data, context.canvas);
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
                },
                error: function(){
                    console.log('Error getting SharePoint schema');
                }
            });

            isAlreadyInCanvas(jsonParams, paramsSharepoint, ID);
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
            icon.setColor('#1a9a6c');
            $('#dialog-input-sharepoint-'+ID).modal('hide');
        });
    },
    
    addEntity: function(optionalIndex)
    {
	   	 var label = new draw2d.shape.basic.Label({
	   	     text: gettext('Input'),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
	   	     resizeable:true
	   	 });

	     var output = label.createPort("output");
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     } else {
	         this.add(label);
         }
         
         listLabel.push([this.id, [], [output.name]]);
         return label;
    },

    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
    setName: function(name)
    {
        this.classLabel.setText(name);
        return this;
    },
     
    getPersistentAttributes : getPerAttr,
     
    setPersistentAttributes : function(memento)
    {
        this._super(memento);
        this.setName(memento.name);

        if(typeof memento.entities !== "undefined"){
            $.each(memento.entities, $.proxy(function(i,e){
                var entity = this.addEntity(e.text);
                entity.id = e.id;
                entity.getInputPort(0).setName("input_"+e.id);
                entity.getOutputPort(0).setName("output_"+e.id);
            },this));
        }
        return this;
    }

});


//// INPUT XML ////

input_Xml = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_Xml",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3, width:1},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text:"XML", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });

        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-input-xml-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('XML'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-3">'+
                                    '<label class="col-form-label">'+gettext('Choose path:')+'</label><br>'+
                                    '<a href="#" id="select-file-button-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-folder-open margin-r-5"></i>'+gettext('Select path')+'</a>'+
                                '</div>'+
                                '<div class="col-md-9">'+
                                    '<label class="col-form-label">'+gettext('Path:')+'</label>'+
                                    '<input type="text" id="xml-file-'+ID+'" name="file" class="form-control">'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-3">'+
                                    '<label class="col-form-label">'+gettext('Get tags')+':</label><br>'+
                                    '<a href="#" id="get-tags-'+ID+'" class="btn btn-default btn-sm">'+gettext('Get tags')+'</a>'+
                                '</div>'+
                                '<div class="col-md-9">'+
                                    '<select id="tag-list-'+ID+'" multiple style="width:100%;height:200px">'+
                                    '</select>'+
                                '</div>'+
                            '</div>'+
                            '<div>'+
                                '<button type="button" style="float: right;" class="btn btn-default btn-sm" id="quit-'+ID+'"><i class="fa fa-minus" aria-hidden="true"></i></button>'+
                                '<button type="button" style="float: right;" class="btn btn-default btn-sm" id="add-'+ID+'"><i class="fa fa-plus" aria-hidden="true"></i></button>'+
                            '</div><br>'+
                            '<div>'+
                                '<label class="col-form-label" >'+gettext('Schema:')+'</label>'+
                                '<input id="selected-schema-'+ID+'" class="form-control" readonly="readonly"></input>'+
                            '</div>'+
                            '<div>'+
                                '<input type="checkbox" id="add-tags-'+ID+'" value="false" />'+
                                '<label for="checkbox">'+gettext('Add other different tags than the selected schema to all records')+'</label>'+											
                            '</div>'+
                            '<div>'+
                                '<input id="other-tags-'+ID+'" class="form-control" readonly="readonly"></input>'+
                            '</div>'+
                            '<div>'+
                                '<label class="col-form-label" id ="advanced-param-'+ID+'">'+gettext('Advanced Parameters')+'</label>'+
                            '</div>'+
                            '<div id ="more-options-'+ID+'">'+
                                '<div class="row" style="margin-top:8px">'+
                                    '<div class="col-md-4">'+
                                        '<label class="col-form-label">'+gettext('Reading options:')+'</label>'+
                                        '<div class="form-check">'+
                                            '<input type="radio" id="single-'+ID+'" name="reading-'+ID+'" class="form-check-input" value="single" checked="checked">'+
                                            '<label for="single" class="form-check-label">'+gettext('Single XML file')+'</label>'+
                                        '</div>'+
                                        '<div class="form-check">'+
                                            '<input type="radio" id="multiple-'+ID+'" name="reading-'+ID+'" class="form-check-input" value="multiple">'+
                                            '<label for="multiple" class="form-check-label">'+gettext('All files in a folder')+'</label>'+
                                        '</div>'+
                                    '</div>'+
                                    '<div class="col-md-8" style="padding-top:20px">'+
                                        '<input type="checkbox" name="checkbox-xml" id="move-'+ID+'"/>'+
                                        '<label for="move-'+ID+'">'+gettext('Do you want to (re)-move the files after the process is over?')+'</label>'+
                                    '</div>'+
                                '</div>'+
                                '<div class="row" style="margin-top:8px">'+
                                    '<div class="col-md-3">'+
                                        '<label class="col-form-label">'+gettext('Choose path:')+'</label><br>'+
                                        '<a href="#" id="select-folder-button-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-folder-open margin-r-5"></i>'+gettext('Select folder')+'</a>'+
                                    '</div>'+
                                    '<div class="col-md-9">'+
                                        '<label class="col-form-label">'+gettext('Path:')+'</label>'+
                                        '<input type="text" id="folder-'+ID+'" name="folder" class="form-control" placeholder="'+gettext('For removing files leave this input empty')+'">'+
                                    '</div>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-xml-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>') 

        $("#advanced-param-"+ID).click(function(){
            $("#more-options-"+ID).slideToggle("slow");
        });

        var context = this

        $("#move-"+ID).change(function() {
            if($("#move-"+ID).is(':checked')){
                $("#select-folder-button-"+ID).attr('disabled', false)
                $("#folder-"+ID).attr('disabled', false)
                $("#move-"+ID).val('true')
            }else{
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
                $("#move-"+ID).val('')
            }
        });

        $('input:radio[name="reading-'+ID+'"]').change(function() {

            if($(this).val()=='single'){
                $("#move-"+ID).prop('checked', false)
                $("#move-"+ID).attr('disabled', true)
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
            }else{
                $("#move-"+ID).attr('disabled', false)
            }
        });

        icon.on("click", function(){


            $('#tag-list-'+ID+' option').each(function(){

                level = $(this).val().split('-')[0]
                tab = '\xa0\xa0\xa0\xa0'.repeat(level)

                $(this).text(tab+$(this).text())

            });

            $('#select-file-button-'+ID).click(function (e) {
                if ($('input:radio[name="reading-'+ID+'"]:checked').val()=='single'){
                    window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");

                    getPathFile('xml', ID)
                }else{
                    window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");

                    getPathFile('xml/', ID)
                }
            });

            $('#select-folder-button-'+ID).click(function (e) {
                window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");

                getPathFile('folder', ID)
            });

            if ($('input:radio[name="reading-'+ID+'"]:checked').val()=='single'){
                $("#move-"+ID).prop('checked', false)
                $("#move-"+ID).attr('disabled', true)
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
                $("#more-options-"+ID).slideUp("slow");
            }

            if($("#move-"+ID).is(':checked')){
                $("#select-folder-button-"+ID).attr('disabled', false)
                $("#folder-"+ID).attr('disabled', false)
                $("#move-"+ID).val('true')
            }else{
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
                $("#move-"+ID).val('')
            }

            if($("#add-tags-"+ID).is(':checked')){
                $("#add-tags-"+ID).val('true')
            }else{
                $("#add-tags-"+ID).val('false')

            };

            $("#add-tags-"+ID).change(function() {
                if($("#add-tags-"+ID).is(':checked')){
                    $("#add-tags-"+ID).val('true')
                }else{
                    $("#add-tags-"+ID).val('false')
    
                };
            });

            $('#dialog-input-xml-'+ID).modal('show')

        });


        $('#get-tags-'+ID).on("click", function(){
                                
            var formDataXmlTags = new FormData();

            formDataXmlTags.append('file', $('#xml-file-'+ID).val())
            formDataXmlTags.append('reading', $('input:radio[name="reading-'+ID+'"]:checked').val())

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_xml_tags/',
                data: formDataXmlTags,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    $('#tag-list-'+ID).empty()
                    get_ = []

                    for (i = 0; i < data.length; i++){

                        level = parseInt(data[i][0].split('-')[0])

                        tab = '&emsp;'.repeat(level)

                        $('#tag-list-'+ID).append('<option value="'+data[i][0]+'">'+tab+data[i][1]+'</option>')
                        
                        get_.push(data[i])
                    }
                }
            })
        });


        $('#tag-list-'+ID).dblclick(function(){

            valueUnsel = $(this).val()
            
            level = String(parseInt($(this).val()[0].split('-')[0])+1)
            tag = $('#tag-list-'+ID+' option:selected').text().trim()

            $('#tag-list-'+ID+' option[value='+level+'-'+tag+']').prop("selected", true);
            $('#tag-list-'+ID+' option[value='+valueUnsel+']').prop("selected", false);
        
        });

        $( "#add-"+ID ).click(function() {

            textArray =[]

            $('#tag-list-'+ID+' option:selected').each(function()
                {
                    textArray.push($(this).text().trim())
                });

            if ($("#add-tags-"+ID).val()=='false'){
                //console.log($('#tag-list-'+ID+' option:selected').text())
                $('#selected-schema-'+ID).val(textArray)
            }else{

                if($('#other-tags-'+ID).val()==''){
                    $('#other-tags-'+ID).val(textArray)
                }else{
                    $('#other-tags-'+ID).val($('#other-tags-'+ID).val()+','+textArray)
                }
                
            }

        });

        $( "#quit-"+ID ).click(function() {

            if ($("#add-tags-"+ID).val()=='false'){
                $('#selected-schema-'+ID).val('')
            }else{

                tagsArray = $('#other-tags-'+ID).val().split(',')
                tagsArray.pop()
                $('#other-tags-'+ID).val(tagsArray)
                
            }

        });


        $('#input-xml-accept-'+ID).click(function() {

            if (typeof get_ === 'undefined'){
                get_ = []
                $("#tag-list-"+ID+" option").each(function()
                    {
                        get_.push([$(this).val(), $(this).text().trim()])
                    });
            }
            
            var paramsXml = {"id": ID,
            "parameters": [
                {"get_tag-list":  get_ ,
                "xml-file": $('#xml-file-'+ID).val(),
                "tag-list": [$('#tag-list-'+ID).val(), $('#tag-list-'+ID+' option:selected').text().trim()],
                "selected-schema": $('#selected-schema-'+ID).val(),
                "add-tags": $("#add-tags-"+ID).val(),
                "other-tags": $('#other-tags-'+ID).val(),
                "reading": $('input:radio[name="reading-'+ID+'"]:checked').val(),
                "move": $('#move-'+ID).val(),
                "folder": $('#folder-'+ID).val()
                }
            ]}

            
            var schema = $('#selected-schema-'+ID).val().split(',').concat($('#other-tags-'+ID).val().split(','))
            
            paramsXml['schema'] = schema
            paramsXml['parameters'][0]['schema'] = schema

            passSchemaToEdgeConnected(ID, listLabel, schema, context.canvas)

            var formDataSchemaXml = new FormData();
            
            formDataSchemaXml.append('jsonParamsXml', JSON.stringify(paramsXml))

            isAlreadyInCanvas(jsonParams, paramsXml, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#1a9a6c')

            $('#dialog-input-xml-'+ID).modal('hide')
        })
    },
    
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text: gettext('Input'),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
	   	     resizeable:true
	   	 });

	     var output= label.createPort("output");
         
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
         }
         
         listLabel.push([this.id, [], [output.name]])

         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }

});

//// INPUT SHAPEFILE ////

input_Shp = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_Shp",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text:"Shapefile", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
       
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-input-shp-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('Shapefile'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-3">'+
                                    '<label class="col-form-label">'+gettext('Choose shapefile:')+'</label><br>'+
                                    '<a href="#" id="select-file-button-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-folder-open margin-r-5"></i>'+gettext('Select file')+'</a>'+
                                '</div>'+
                                '<div class="col-md-9">'+
                                    '<label class="col-form-label">'+gettext('Path:')+'</label>'+
                                    '<input type="text" id="shp-file-'+ID+'" name="file" class="form-control">'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Encoding:')+'</label>'+
                                    '<select id="encode-'+ID+'" class="form-control">'+
                                        '<option value="LATIN1">LATIN1</option>'+
                                        '<option value="UTF-8">UTF-8</option>'+
                                        '<option value="ISO-8859-15">ISO-8859-15</option>'+
                                        '<option value="WINDOWS-1252">WINDOWS-1252</option>'+
                                        '<option value="CP850">CP850 (MS-DOS)</option>'+
                                    '</select>'+
                                '</div>'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">EPSG:</label>'+
                                    '<select id="epsg-'+ID+'" class="form-control">'+
                                        '<option value="">'+gettext('Insert if PRJ is not loaded')+'</option>'+
                                    '</select>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-shp-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        for(i=0;i<srs.length;i++){

            epsg = srs[i].code.split(":")[1]

            $('#epsg-'+ID).append(
                '<option value="'+epsg+'">'+srs[i].code+' - '+srs[i].title+'</option>'
            );
        }

        getPathFile('shp', ID)

        var context = this

        icon.on("click", function(){

            $('#dialog-input-shp-'+ID).modal('show')

        });

        $('#input-shp-accept-'+ID).click(function() {

            var paramsSHP = {"id": ID,
            "parameters": [
            { "shp-file": $('#shp-file-'+ID).val(),
              "encode": $('#encode-'+ID).val(),
              "epsg": $('#epsg-'+ID).val()}
            ]}

            var formDataSchemaShape = new FormData();
            formDataSchemaShape.append('file', $('#shp-file-'+ID).val())

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_shape/',
                data: formDataSchemaShape,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    data.unshift('ogc_fid')
                    paramsSHP['schema'] = data
                    isAlreadyInCanvas(jsonParams, paramsSHP, ID)
                    passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
                    }
                })
    
            isAlreadyInCanvas(jsonParams, paramsSHP, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#1a9a6c')
            
            $('#dialog-input-shp-'+ID).modal('hide')
        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text:gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	     var output= label.createPort("output");
	     
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
	     }
         
         listLabel.push([this.id, [], [output.name]])
         
         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// INPUT GEOPACKAGE ////

input_Gpkg = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_Gpkg",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text:"GeoPackage", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
       
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-input-gpkg-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('GeoPackage'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-3">'+
                                    '<label class="col-form-label">'+gettext('Choose GeoPackage:')+'</label><br>'+
                                    '<a href="#" id="select-file-button-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-folder-open margin-r-5"></i>'+gettext('Select file')+'</a>'+
                                '</div>'+
                                '<div class="col-md-9">'+
                                    '<label class="col-form-label">'+gettext('Path:')+'</label>'+
                                    '<input type="text" id="gpkg-file-'+ID+'" name="file" class="form-control">'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-12">'+
                                    '<label class="col-form-label">'+gettext('GeoPackage layer:')+'</label>'+
                                    '<select id="gpkg-layer-'+ID+'" class="form-control">'+
                                        '<option value="">'+gettext('Select a layer')+'</option>'+
                                    '</select>'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Encoding:')+'</label>'+
                                    '<select id="encode-gpkg-'+ID+'" class="form-control">'+
                                        '<option value="UTF-8">UTF-8</option>'+
                                        '<option value="LATIN1">LATIN1</option>'+
                                        '<option value="ISO-8859-15">ISO-8859-15</option>'+
                                        '<option value="WINDOWS-1252">WINDOWS-1252</option>'+
                                    '</select>'+
                                '</div>'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">EPSG:</label>'+
                                    '<select id="epsg-gpkg-'+ID+'" class="form-control">'+
                                        '<option value="">'+gettext('Insert if CRS is not detected')+'</option>'+
                                    '</select>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-gpkg-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        for(i=0;i<srs.length;i++){

            epsg = srs[i].code.split(":")[1]

            $('#epsg-gpkg-'+ID).append(
                '<option value="'+epsg+'">'+srs[i].code+' - '+srs[i].title+'</option>'
            );
        }

        function loadGpkgLayers(fileVal, preferredLayer){
            var formData = new FormData();
            formData.append('file', fileVal);
            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_gpkg/',
                data: formData,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false,
                contentType: false,
                processData: false,
                success: function (data) {
                    var layers = (data && data.layers) ? data.layers : [];
                    var select = $('#gpkg-layer-'+ID);
                    select.empty();
                    select.append('<option value="">'+gettext('Select a layer')+'</option>');
                    for (var li = 0; li < layers.length; li++) {
                        select.append('<option value="'+layers[li]+'">'+layers[li]+'</option>');
                    }
                    if (preferredLayer && layers.indexOf(preferredLayer) >= 0) {
                        select.val(preferredLayer);
                    } else if (layers.length === 1) {
                        select.val(layers[0]);
                    }
                }
            });
        }

        if (!window._gpkgFileSelectedHandlers) {
            window._gpkgFileSelectedHandlers = {};
        }
        window._gpkgFileSelectedHandlers[ID] = function(fileVal){
            loadGpkgLayers(fileVal);
        };

        getPathFile('gpkg', ID)

        var context = this

        icon.on("click", function(){

            $('#dialog-input-gpkg-'+ID).modal('show')

        });

        $('#input-gpkg-accept-'+ID).click(function() {

            var paramsGPKG = {"id": ID,
            "parameters": [
            { "gpkg-file": $('#gpkg-file-'+ID).val(),
              "gpkg-layer": $('#gpkg-layer-'+ID).val(),
              "encode": $('#encode-gpkg-'+ID).val(),
              "epsg": $('#epsg-gpkg-'+ID).val()}
            ]}

            var formDataSchemaGpkg = new FormData();
            formDataSchemaGpkg.append('file', $('#gpkg-file-'+ID).val())
            formDataSchemaGpkg.append('layer', $('#gpkg-layer-'+ID).val())

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_gpkg/',
                data: formDataSchemaGpkg,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    var schema = (data && data.schema) ? data.schema.slice() : [];
                    schema.unshift('ogc_fid')
                    paramsGPKG['schema'] = schema
                    isAlreadyInCanvas(jsonParams, paramsGPKG, ID)
                    passSchemaToEdgeConnected(ID, listLabel, schema, context.canvas)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
                    }
                })
    
            isAlreadyInCanvas(jsonParams, paramsGPKG, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#1a9a6c')
            
            $('#dialog-input-gpkg-'+ID).modal('hide')
        });
    },
     
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text:gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	     var output= label.createPort("output");
	     
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
	     }
         
         listLabel.push([this.id, [], [output.name]])
         
         return label;
    },
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     getPersistentAttributes : getPerAttr,
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});
window.input_Gpkg = input_Gpkg;

//// INPUT ORACLE ////

input_Oracle = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_Oracle",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3, width:1},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text:"Oracle", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });

        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-input-oracle-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('Oracle'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label form="db" class="col-form-label">'+gettext('DB Connection:')+'</label>'+
                                '<select id="db-'+ID+'" class="form-control"></select>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Get owners')+':</label><br>'+
                                    '<a href="#" id="get-owners-'+ID+'" class="btn btn-default btn-sm">'+gettext('Get owners')+'</a>'+
                                '</div>'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">'+gettext('Owners:')+'</label>'+
                                    '<select class="form-control" id="owner-name-'+ID+'"> </select>'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Get tables')+':</label><br>'+
                                    '<a href="#" id="get-tables-'+ID+'" class="btn btn-default btn-sm">'+gettext('Get tables')+'</a>'+
                                '</div>'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">'+gettext('Tables:')+'</label>'+
                                    '<select class="form-control" id="table-name-'+ID+'"> </select>'+
                                '</div>'+
                            '</div>'+
                            '<br><br><br>'+ 
                            '<div class="col-md-12">'+
                                '<input type="checkbox" name="checkbox-oracle" id="checkbox-'+ID+'"/>'+
                                '<label for="checkbox">'+gettext('Do you want to write a SQL statement?')+'</label>'+											
                            '</div>'+
                            '<div class="more-options-'+ID+'">'+
                                '<label class="col-form-label">'+gettext('SQL statement:')+'</label>'+
                                '<textarea id="sql-'+ID+'" rows="10" class="form-control" placeholder=""></textarea>'+
                            '</div>'+
                            
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-oracle-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')




        var context = this

        for(i=0;i<dbc.length;i++){

            if(dbc[i].type == 'Oracle'){
                $('#db-'+ID).append(
                    '<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>'
                );
            }
        };

        $(".more-options-"+ID).slideUp("slow")
        

        $("#checkbox-"+ID).change(function() {
            if($("#checkbox-"+ID).is(':checked')){
                $(".more-options-"+ID).slideDown("slow")
                $("#checkbox-"+ID).val("true")
            }else{
                $(".more-options-"+ID).slideUp("slow")
                $("#checkbox-"+ID).val("")
            }
        });
        

        icon.on("click", function(){

            optionList = []
            $('#db-'+ID+' option').each(function() {
                optionList.push($(this).val())
              });

            for(i=0;i<dbc.length;i++){

                if(dbc[i].type == 'Oracle'){

                    if (! optionList.includes(dbc[i].name)){
                        $('#db-'+ID).append(
                            '<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>'
                        );
                    }

                }
            };

            $('#dialog-input-oracle-'+ID).modal('show')

            if($("#checkbox-"+ID).is(':checked')){
                $(".more-options-"+ID).slideDown("slow")
                $("#checkbox-"+ID).val("true")
                // Inicializar el editor SQL de Oracle si existe la función
                if (typeof window.initEtlSqlEditor === 'function' && !window.etlSqlEditors['sql-'+ID]) {
                    window.initEtlSqlEditor('sql-'+ID, 'oracle');
                }
                if (typeof window.refreshEtlSqlEditor === 'function') {
                    window.refreshEtlSqlEditor('sql-'+ID);
                }
            }else{
                $(".more-options-"+ID).slideUp("slow")
                $("#checkbox-"+ID).val("")
            }
            
        });

        // Inicializar CodeMirror cuando se hace check en el checkbox de Oracle
        $("#checkbox-"+ID).on('change', function() {
            if($(this).is(':checked')){
                setTimeout(function() {
                    if (typeof window.initEtlSqlEditor === 'function' && !window.etlSqlEditors['sql-'+ID]) {
                        window.initEtlSqlEditor('sql-'+ID, 'oracle');
                    }
                }, 300);
            }
        });

        $('#get-owners-'+ID).on("click", function(){
                                
            var paramsOracleOwners = {"id": ID,
            "parameters": [
                {"db": $('#db-'+ID).val()}
            ]}

            var formDataOracleOwners = new FormData();
            
            formDataOracleOwners.append('jsonParamsOracle', JSON.stringify(paramsOracleOwners))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_owners_oracle/',
                data: formDataOracleOwners,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    refillSelectPreserving($('#owner-name-'+ID), data, getStoredParamValue(ID, 'owner-name'))
                }
            })
        });

        $('#get-tables-'+ID).on("click", function(){
                            
            var paramsOracleTables = {"id": ID,
            "parameters": [
                {"db": $('#db-'+ID).val(),
                "owner-name": $('#owner-name-'+ID).val()}
            ]}

            var formDataOracleTables = new FormData();
            
            formDataOracleTables.append('jsonParamsOracle', JSON.stringify(paramsOracleTables))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_tables_oracle/',
                data: formDataOracleTables,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    refillSelectPreserving($('#table-name-'+ID), data, getStoredParamValue(ID, 'table-name'))
                }
            })
        });


        $('#input-oracle-accept-'+ID).click(function() {
            // Obtener valor SQL de CodeMirror si está disponible
            var sqlValue = (typeof window.getEtlSqlEditorValue === 'function') 
                ? window.getEtlSqlEditorValue('sql-'+ID) 
                : $('#sql-'+ID).val();
            
            var paramsOracle = {"id": ID,
            "parameters": [
                {"db": $('#db-'+ID).val(),
                "owner-name": $('#owner-name-'+ID).val(),
                "table-name": $('#table-name-'+ID).val(),
                "checkbox": $("#checkbox-"+ID).val(),
                "sql": sqlValue}
            ]}

            var formDataSchemaOracle = new FormData();
            
            formDataSchemaOracle.append('jsonParamsOracle', JSON.stringify(paramsOracle))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_oracle/',
                data: formDataSchemaOracle,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    paramsOracle['schema'] = data
                    isAlreadyInCanvas(jsonParams, paramsOracle, ID)

                    passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
                    
                    }
                })
            
            isAlreadyInCanvas(jsonParams, paramsOracle, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#1a9a6c')

            $('#dialog-input-oracle-'+ID).modal('hide')
        });

    },
    
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text: gettext('Input'),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
	   	     resizeable:true
	   	 });

	     var output= label.createPort("output");
         
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
         }
         
         listLabel.push([this.id, [], [output.name]])

         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }

});

//// INPUT SQL SERVER ////

input_SqlServer = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_SqlServer",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3, width:1},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text:"SQL Server", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });

        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-input-sql-server-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('SQL Server'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label form="db" class="col-form-label">'+gettext('DB Connection:')+'</label>'+
                                '<select id="db-'+ID+'" class="form-control"></select>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Get schemas')+':</label><br>'+
                                    '<a href="#" id="get-schemas-'+ID+'" class="btn btn-default btn-sm">'+gettext('Get schemas')+'</a>'+
                                '</div>'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">'+gettext('Schema')+':</label>'+
                                    '<select class="form-control" id="schema-name-'+ID+'"> </select>'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Get tables')+':</label><br>'+
                                    '<a href="#" id="get-tables-'+ID+'" class="btn btn-default btn-sm">'+gettext('Get tables')+'</a>'+
                                '</div>'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">'+gettext('Table')+':</label>'+
                                    '<select class="form-control" id="table-name-'+ID+'"> </select>'+
                                '</div>'+
                            '</div>'+
                            '<br><br><br>'+ 
                            '<div class="col-md-12">'+
                                '<input type="checkbox" name="checkbox-sql-server" id="checkbox-'+ID+'"/>'+
                                '<label for="checkbox">'+gettext('Do you want to write a SQL statement?')+'</label>'+											
                            '</div>'+
                            '<div class="more-options-'+ID+'">'+
                                '<label class="col-form-label">'+gettext('SQL statement:')+'</label>'+
                                '<textarea id="sql-'+ID+'" rows="10" class="form-control" placeholder=""></textarea>'+
                            '</div>'+
                            
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-sql-server-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        var context = this

        for(i=0;i<dbc.length;i++){

            if(dbc[i].type == 'SQLServer'){
                $('#db-'+ID).append(
                    '<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>'
                );
            }
        };

        $(".more-options-"+ID).slideUp("slow")
        

        $("#checkbox-"+ID).change(function() {
            if($("#checkbox-"+ID).is(':checked')){
                $(".more-options-"+ID).slideDown("slow")
                $("#checkbox-"+ID).val("true")
            }else{
                $(".more-options-"+ID).slideUp("slow")
                $("#checkbox-"+ID).val("")
            }
        });
        

        icon.on("click", function(){

            if (typeof get_sch === 'undefined'){

                get_sch = []
    
                $("#schema-name-"+ID+" option").each(function()
                    {  
                        get_sch.push($(this).val())
                    }
                );
            }
    
            if (typeof get_tbl === 'undefined'){
    
                get_tbl = []
    
                $("#table-name-"+ID+" option").each(function()
                    {  
                        get_tbl.push($(this).val())
                    }
                );
            }

            optionList = []
            $('#db-'+ID+' option').each(function() {
                optionList.push($(this).val())
              });

            for(i=0;i<dbc.length;i++){

                if(dbc[i].type == 'SQLServer'){

                    if (! optionList.includes(dbc[i].name)){
                        $('#db-'+ID).append(
                            '<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>'
                        );
                    }

                }
            };

            $('#dialog-input-sql-server-'+ID).modal('show')

            if($("#checkbox-"+ID).is(':checked')){
                $(".more-options-"+ID).slideDown("slow")
                $("#checkbox-"+ID).val("true")
                // Inicializar el editor SQL de SQL Server si existe la función
                if (typeof window.initEtlSqlEditor === 'function' && !window.etlSqlEditors['sql-'+ID]) {
                    window.initEtlSqlEditor('sql-'+ID, 'sqlserver');
                }
                if (typeof window.refreshEtlSqlEditor === 'function') {
                    window.refreshEtlSqlEditor('sql-'+ID);
                }
            }else{
                $(".more-options-"+ID).slideUp("slow")
                $("#checkbox-"+ID).val("")
            }
            
        });

        // Inicializar CodeMirror cuando se hace check en el checkbox de SQL Server
        $("#checkbox-"+ID).on('change', function() {
            if($(this).is(':checked')){
                setTimeout(function() {
                    if (typeof window.initEtlSqlEditor === 'function' && !window.etlSqlEditors['sql-'+ID]) {
                        window.initEtlSqlEditor('sql-'+ID, 'sqlserver');
                    }
                }, 300);
            }
        });

        $('#get-schemas-'+ID).on("click", function(){
                                
            var paramsSQLServerSchemas = {"id": ID,
            "parameters": [
                {"db": $('#db-'+ID).val()}
            ]}

            var formDataSQLServerSchemas = new FormData();
            
            formDataSQLServerSchemas.append('jsonParamsSQLServer', JSON.stringify(paramsSQLServerSchemas))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schemas_sqlserver/',
                data: formDataSQLServerSchemas,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    $('#schema-name-'+ID).empty()
                    get_sch = []

                    for (i = 0; i < data.length; i++){
                        $('#schema-name-'+ID).append('<option>'+data[i]+'</option>')
                        get_sch.push(data[i])

                    }
                }
            })
        });

        $('#get-tables-'+ID).on("click", function(){
                            
            var paramsSqlServerTables = {"id": ID,
            "parameters": [
                {"db": $('#db-'+ID).val(),
                "schema-name": $('#schema-name-'+ID).val()}
            ]}

            var formDataSqlServerTables = new FormData();
            
            formDataSqlServerTables.append('jsonParamsSQLServer', JSON.stringify(paramsSqlServerTables))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_tables_sqlserver/',
                data: formDataSqlServerTables,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    get_tbl = []
                    $('#table-name-'+ID).empty()

                    for (i = 0; i < data.length; i++){
                        $('#table-name-'+ID).append('<option>'+data[i]+'</option>')
                        get_tbl.push(data[i])

                    }
                }
            })
        });


        $('#input-sql-server-accept-'+ID).click(function() {
            // Obtener valor SQL de CodeMirror si está disponible
            var sqlValue = (typeof window.getEtlSqlEditorValue === 'function') 
                ? window.getEtlSqlEditorValue('sql-'+ID) 
                : $('#sql-'+ID).val();
            
            var paramsDataSchemaSqlServer = {"id": ID,
            "parameters": [
                {"get_schema-name": get_sch,
                "get_table-name": get_tbl,
                "db": $('#db-'+ID).val(),
                "schema-name": $('#schema-name-'+ID).val(),
                "table-name": $('#table-name-'+ID).val(),
                "checkbox": $("#checkbox-"+ID).val(),
                "sql": sqlValue}
            ]}

            var formDataDataSchemaSqlServer = new FormData();
            
            formDataDataSchemaSqlServer.append('jsonSqlServer', JSON.stringify(paramsDataSchemaSqlServer))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_data_schema_sqlserver/',
                data: formDataDataSchemaSqlServer,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    paramsDataSchemaSqlServer['schema'] = data
                    isAlreadyInCanvas(jsonParams, paramsDataSchemaSqlServer, ID)

                    passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
                    
                    }
                })
            
            isAlreadyInCanvas(jsonParams, paramsDataSchemaSqlServer, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#1a9a6c')

            $('#dialog-input-sql-server-'+ID).modal('hide')
        });

    },
    
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text: gettext('Input'),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
	   	     resizeable:true
	   	 });

	     var output= label.createPort("output");
         
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
         }
         
         listLabel.push([this.id, [], [output.name]])

         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }

});



//// INPUT POSTGIS////

input_Postgis = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_Postgis",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3, width:1},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text:"PgSQL/PostGIS", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });

        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-input-postgis-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('PostGIS'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label form="db" class="col-form-label">'+gettext('DB Connection:')+'</label>'+
                                '<select id="db-'+ID+'" class="form-control"></select>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Get schemas')+':</label><br>'+
                                    '<a href="#" id="get-schemas-'+ID+'" class="btn btn-default btn-sm">'+gettext('Get schemas')+'</a>'+
                                '</div>'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">'+gettext('Schema:')+'</label>'+
                                    '<select id="schema-name-'+ID+'" class="form-control select2" multiple="false"></select>'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Get tables')+':</label><br>'+
                                    '<a href="#" id="get-tables-'+ID+'" class="btn btn-default btn-sm">'+gettext('Get tables')+'</a>'+
                                '</div>'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">'+gettext('Table name:')+'</label>'+
                                    '<select id="tablename-'+ID+'" class="form-control select2" multiple="false"></select>'+
                                '</div>'+
                            '</div>'+
                            '<div class="col-md-12">'+
                                '<input type="checkbox" name="checkbox-postgres" id="checkbox-'+ID+'"/>'+
                                '<label for="checkbox">'+gettext('Do you want to write a SQL WHERE Clause?')+'</label>'+											
                            '</div>'+
                            '<div class="more-options-'+ID+'">'+
                                '<label class="col-form-label">'+gettext('SQL WHERE Clause:')+'</label>'+
                                '<textarea id="clause-'+ID+'" rows="1" class="form-control" placeholder=""></textarea>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-postgis-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        $('#dialog-input-postgis-'+ID).on('shown.bs.modal', function () {



        });


        for(i=0;i<dbc.length;i++){
            if(dbc[i].type == 'PostgreSQL' || dbc[i].type == 'PostGIS'){
                $('#db-'+ID).append(
                    '<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>'
                );
            }
        };


        $("#checkbox-"+ID).change(function() {
            if($("#checkbox-"+ID).is(':checked')){
                $(".more-options-"+ID).slideDown("slow")
                $("#checkbox-"+ID).val("true")
                // Inicializar el editor SQL de PostgreSQL si existe la función
                setTimeout(function() {
                    if (typeof window.initEtlSqlEditor === 'function' && !window.etlSqlEditors['clause-'+ID]) {
                        window.initEtlSqlEditor('clause-'+ID, 'postgres');
                    }
                }, 300);
            }else{
                $(".more-options-"+ID).slideUp("slow")
                $("#checkbox-"+ID).val("")
            }
        });

        $('#get-schemas-'+ID).on("click", function(){
                                
            var paramsGetSchemas = {"id": ID,
            "parameters": [
                {"db": $('#db-'+ID).val()}
            ]}

            var formDataGetSchemas = new FormData();
            
            formDataGetSchemas.append('jsonParams', JSON.stringify(paramsGetSchemas))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schemas_name_postgres/',
                data: formDataGetSchemas,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    $('#schema-name-'+ID).empty()
                    get_sch = []

                    for (i = 0; i < data.length; i++){
                        $('#schema-name-'+ID).append('<option>'+data[i]+'</option>')
                        get_sch.push(data[i])


                    }
                }
            })
        });


        $('#get-tables-'+ID).on("click", function(){
                                
            var paramsGetSchemas = {"id": ID,
            "parameters": [
                {"db": $('#db-'+ID).val(),
                "schema-name": $('#schema-name-'+ID).val()[0]}
            ]}

            var formDataGetSchemas = new FormData();
            
            formDataGetSchemas.append('jsonParams', JSON.stringify(paramsGetSchemas))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_table_name_postgres/',
                data: formDataGetSchemas,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    get_tbl = []
                    $('#tablename-'+ID).empty()

                    for (i = 0; i < data.length; i++){
                        $('#tablename-'+ID).append('<option>'+data[i]+'</option>')
                        get_tbl.push(data[i])

                    }
                }
            })
        });

        var context = this

        icon.on("click", function(){

            if (typeof get_sch === 'undefined'){

                get_sch = []
    
                $("#schema-name-"+ID+" option").each(function()
                    {  
                        get_sch.push($(this).val())
                    }
                );
            }
    
            if (typeof get_tbl === 'undefined'){
    
                get_tbl = []
    
                $("#tablename-"+ID+" option").each(function()
                    {  
                        get_tbl.push($(this).val())
                    }
                );
            }

            $("#tablename-"+ID).select2({
                tags: true,
                placeholder: gettext('Select or type a table name'),
                width: '100%',
                allowClear: true
            });

            $("#tablename-"+ID).on("select2:selecting", function (e) {
                $(this).val(null).trigger('change');
                const selectedValue = e.params.args.data.id; // Valor seleccionado
                if (!get_tbl.includes(selectedValue)) {
                    get_tbl.push(selectedValue); // Añade el valor seleccionado a la lista si no está
                }
            });

            $("#schema-name-"+ID).select2({
                tags: true,
                placeholder: gettext('Select or type a schema name'),
                width: '100%',
                allowClear: true
            });

            $("#schema-name-"+ID).on("select2:selecting", function (e) {
                $(this).val(null).trigger('change');
                const selectedValue = e.params.args.data.id; // Valor seleccionado
                if (!get_sch.includes(selectedValue)) {
                    get_sch.push(selectedValue); // Añade el valor seleccionado a la lista si no está
                }
            });

            optionList = []
            $('#db-'+ID+' option').each(function() {
                optionList.push($(this).val())
              });
    
            for(i=0;i<dbc.length;i++){
                if(dbc[i].type == 'PostgreSQL' || dbc[i].type == 'PostGIS'){
    
                    if (! optionList.includes(dbc[i].name)){
                        $('#db-'+ID).append(
                            '<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>'
                        );
                    }
    
                }
            };

            $('#dialog-input-postgis-'+ID).modal('show')

            if($("#checkbox-"+ID).is(':checked')){
                $(".more-options-"+ID).slideDown("slow")
                $("#checkbox-"+ID).val("true")
                // Inicializar el editor SQL de PostgreSQL si existe la función
                if (typeof window.initEtlSqlEditor === 'function' && !window.etlSqlEditors['clause-'+ID]) {
                    window.initEtlSqlEditor('clause-'+ID, 'postgres');
                }
                if (typeof window.refreshEtlSqlEditor === 'function') {
                    window.refreshEtlSqlEditor('clause-'+ID);
                }
            }else{
                $(".more-options-"+ID).slideUp("slow")
                $("#checkbox-"+ID).val("")
            }
        });

        $('#input-postgis-accept-'+ID).click(function() {
            // Obtener valor SQL de CodeMirror si está disponible
            var clauseValue = (typeof window.getEtlSqlEditorValue === 'function') 
                ? window.getEtlSqlEditorValue('clause-'+ID) 
                : $('#clause-'+ID).val();
                
            var paramsPostgis = {"id": ID,
            "parameters": [
                {"get_schema-name": get_sch,
                "get_tablename": get_tbl,
                "db": $('#db-'+ID).val(),
                "schema-name": $('#schema-name-'+ID).val()[0],
                "tablename": $('#tablename-'+ID).val()[0],
                "checkbox": $("#checkbox-"+ID).val(),
                "clause": clauseValue}
            ]}

            var formDataSchemaPostgis = new FormData();
            
            formDataSchemaPostgis.append('jsonParamsPostgres', JSON.stringify(paramsPostgis))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_postgresql/',
                data: formDataSchemaPostgis,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    paramsPostgis['schema'] = data
                    paramsPostgis['parameters'][0]['schema'] = data

                    passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
                    
                    isAlreadyInCanvas(jsonParams, paramsPostgis, ID)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
                    
                    icon.setColor('#1a9a6c')
                    
                    $('#dialog-input-postgis-'+ID).modal('hide')
                    
                }
            })
        });
    },
    
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text: gettext('Input'),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
	   	     resizeable:true
	   	 });

	     var output= label.createPort("output");
         
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
         }
         
         listLabel.push([this.id, [], [output.name]])

         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }

});

//// INPUT KMZ/KML ////

input_Kml = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "input_Kml",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text:"KML/KMZ",
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#83d0c9", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
       
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-input-kml-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('KML/KMZ'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-3">'+
                                    '<label class="col-form-label">'+gettext('Choose file:')+'</label><br>'+
                                    '<a href="#" id="select-file-button-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-folder-open margin-r-5"></i>'+gettext('Select file')+'</a>'+
                                '</div>'+
                                '<div class="col-md-9">'+
                                    '<label class="col-form-label">'+gettext('Path:')+'</label>'+
                                    '<input type="text" id="kml-kmz-file-'+ID+'" name="file" class="form-control">'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Encoding:')+'</label>'+
                                    '<select id="encode-'+ID+'" class="form-control">'+
                                        '<option value="LATIN1">LATIN1</option>'+
                                        '<option value="UTF-8">UTF-8</option>'+
                                        '<option value="ISO-8859-15">ISO-8859-15</option>'+
                                        '<option value="WINDOWS-1252">WINDOWS-1252</option>'+
                                    '</select>'+
                                '</div>'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">EPSG:</label>'+
                                    '<select id="epsg-'+ID+'" class="form-control">'+
                                        '<option value="">'+gettext('Insert if needed')+'</option>'+
                                    '</select>'+
                                '</div>'+
                            '</div>'+
                            '<div style="margin-top:12px">'+
                                '<label class="col-form-label" id="advanced-param-'+ID+'">'+gettext('Advanced Parameters')+'</label>'+
                            '</div>'+
                            '<div id="more-options-'+ID+'">'+
                                '<div>'+
                                    '<input type="checkbox" name="checkbox-excel" id="move-'+ID+'"/>'+
                                    '<label for="checkbox">'+gettext('Do you want to (re)-move the files after the process is over?')+'</label>'+
                                '</div>'+
                                '<div class="row" style="margin-top:8px">'+
                                    '<div class="col-md-4">'+
                                        '<label class="col-form-label">'+gettext('Choose path:')+'</label><br>'+
                                        '<a href="#" id="select-folder-button-'+ID+'" class="btn btn-default btn-sm"><i class="fa fa-folder-open margin-r-5"></i>'+gettext('Select folder')+'</a>'+
                                    '</div>'+
                                    '<div class="col-md-8">'+
                                        '<label class="col-form-label">'+gettext('Path:')+'</label>'+
                                        '<input type="text" id="folder-'+ID+'" name="folder" class="form-control" placeholder="'+gettext('For removing files leave this input empty')+'">'+
                                    '</div>'+
                                '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="input-kml-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        for(i=0;i<srs.length;i++){

            epsg = srs[i].code.split(":")[1]

            $('#epsg-'+ID).append(
                '<option value="'+epsg+'">'+srs[i].code+' - '+srs[i].title+'</option>'
            );
        }

        getPathFile('kml-kmz', ID)

        var context = this

        $("#advanced-param-"+ID).click(function(){
            $("#more-options-"+ID).slideToggle("slow");
        });

        $("#move-"+ID).change(function() {
            if($("#move-"+ID).is(':checked')){
                $("#select-folder-button-"+ID).attr('disabled', false)
                $("#folder-"+ID).attr('disabled', false)
                $("#move-"+ID).val('true')
            }else{
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
                $("#move-"+ID).val('')
            }
        });


        icon.on("click", function(){

            $('#select-file-button-'+ID).click(function (e) {
                window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");

                getPathFile('kml-kmz', ID)

            });


            $('#select-folder-button-'+ID).click(function (e) {
                window.open("/gvsigonline/filemanager/?popup=1","Ratting","width=640, height=480,left=150,top=200,toolbar=0,status=0,scrollbars=1");

                getPathFile('folder', ID)
            });


            $("#more-options-"+ID).slideUp("slow");

            if($("#move-"+ID).is(':checked')){
                $("#select-folder-button-"+ID).attr('disabled', false)
                $("#folder-"+ID).attr('disabled', false)
                $("#move-"+ID).val('true')
                $("#more-options-"+ID).slideDown("slow");
            }else{
                $("#select-folder-button-"+ID).attr('disabled', true)
                $("#folder-"+ID).attr('disabled', true)
                $("#move-"+ID).val('')
            }

            $('#dialog-input-kml-'+ID).modal('show')
        })

        $('#input-kml-accept-'+ID).click(function() {

            var paramsKml = {"id": ID,
            "parameters": [
            { "kml-kmz-file": $('#kml-kmz-file-'+ID).val(),
              "encode": $('#encode-'+ID).val(),
              "epsg": $('#epsg-'+ID).val(),
              //"reading": $('input:radio[name="reading-'+ID+'"]:checked').val(),
              "move": $('#move-'+ID).val(),
              "folder": $('#folder-'+ID).val()}
            ]}

            var formDataSchemaKML = new FormData();
            formDataSchemaKML.append('file', $('#kml-kmz-file-'+ID).val())

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_kml/',
                data: formDataSchemaKML,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    paramsKml['schema'] = data
                    isAlreadyInCanvas(jsonParams, paramsKml, ID)
                    passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
                    }
                })
    
            isAlreadyInCanvas(jsonParams, paramsKml, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#1a9a6c')
            
            $('#dialog-input-kml-'+ID).modal('hide')
        })


    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	 var label =new draw2d.shape.basic.Label({
	   	     text:gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	     var output= label.createPort("output");
	     
         output.setName("output_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
	     }
         
         listLabel.push([this.id, [], [output.name]])
         
         return label;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

/////////////////////////////////////////////////// CREATORS ///////////////////////////////////////////////////////////
//// GRID ////

crea_Grid = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "crea_Grid",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3, width:1},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Grid"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#5fad7e",
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });

        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-create-grid-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('Grid'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+

                            '<div>'+
                                '<label class="col-form-label">'+gettext('How to create the grid?')+'</label>'+
                                '<div class="form-check">'+
                                    '<input type="radio" id="extent-'+ID+'" name="create-'+ID+'" class="form-check-input" value="Extent" checked="checked">'+
                                    '<label for="create" class="form-check-label">'+gettext('Grid from extent of input geometry')+'</label>'+
                                '</div>'+
                                
                                '<div class="form-check">'+
                                    '<input type="radio" id="coordinates-'+ID+'" name="create-'+ID+'" class="form-check-input" value="Coordinates">'+
                                    '<label for="create" class="form-check-label">'+gettext('Grid from initial coordinates (Lower left corner)')+'</label>'+
                                '</div>'+
                            '</div>'+

                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Rows')+'</label>'+
                                    '<input type="number" id="rows-'+ID+'" value=0 min="1" class="form-control" disabled pattern="^[0-9]+">'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Columns')+'</label>'+
                                    '<input type="number" id="columns-'+ID+'" value=0 min="1" class="form-control" disabled pattern="^[0-9]+">'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Width')+'</label>'+
                                    '<input type="number" id="width-'+ID+'" value=0 min="0" class="form-control" pattern="^[0-9]+">'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Height')+'</label>'+
                                    '<input type="number" id="height-'+ID+'" value=0 min="0" class="form-control" pattern="^[0-9]+">'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Initial X')+'</label>'+
                                    '<input type="number" id="init-x-'+ID+'" value=0 min="0" class="form-control" disabled pattern="^[0-9]+">'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Initial Y')+'</label>'+
                                    '<input type="number" id="init-y-'+ID+'" value=0 min="0" class="form-control" disabled pattern="^[0-9]+">'+
                                '</div>'+
                            '</div>'+

                            '<div>'+
                                '<label class="col-form-label">'+gettext("EPSG")+'</label>'+
                                '<select id="epsg-'+ID+'" class="form-control">'+
                                    '<option value="">----</option>'+
                                '</select>'+
                            '</div>'+
                        
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="create-grid-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        var context = this

        for(i=0;i<srs.length;i++){

            epsg = srs[i].code.split(":")[1]

            $('#epsg-'+ID).append(
                '<option value="'+epsg+'">'+srs[i].code+' - '+srs[i].title+'</option>'
            );
        }

        $('input:radio[name="create-'+ID+'"]').change(function(){
            if ($(this).val() == 'Extent'){
                
                $('#rows-'+ID).prop('disabled', true)
                $('#columns-'+ID).prop('disabled', true)
                $('#init-x-'+ID).prop('disabled', true)
                $('#init-y-'+ID).prop('disabled', true)
                $('#epsg-'+ID).prop('disabled', true)
                
            }
            else if ($(this).val() == 'Coordinates'){
            
                $('#rows-'+ID).prop('disabled', false)
                $('#columns-'+ID).prop('disabled', false)
                $('#init-x-'+ID).prop('disabled', false)
                $('#init-y-'+ID).prop('disabled', false)
                $('#epsg-'+ID).prop('disabled', false)
            }
        });

        icon.on("click", function(){

            if ($('input:radio[name="create-'+ID+'"]:checked').val() == 'Extent'){

                $('#rows-'+ID).prop('disabled', true)
                $('#columns-'+ID).prop('disabled', true)
                $('#init-x-'+ID).prop('disabled', true)
                $('#init-y-'+ID).prop('disabled', true)
                $('#epsg-'+ID).prop('disabled', true)

            }
            else if ($('input:radio[name="create-'+ID+'"]:checked').val() == 'Coordinates'){
                
                $('#rows-'+ID).prop('disabled', false)
                $('#columns-'+ID).prop('disabled', false)
                $('#init-x-'+ID).prop('disabled', false)
                $('#init-y-'+ID).prop('disabled', false)
                $('#epsg-'+ID).prop('disabled', false)
            }

            $('#dialog-create-grid-'+ID).modal('show')

        });

        $('#create-grid-accept-'+ID).click(function() {
                
            var paramsGrid = {"id": ID,
            "parameters": [
                {"create": $('input:radio[name="create-'+ID+'"]:checked').val(),
                "rows": $('#rows-'+ID).val(),
                "columns": $('#columns-'+ID).val(),
                "width": $("#width-"+ID).val(),
                "height": $('#height-'+ID).val(),
                "init-x": $('#init-x-'+ID).val(),
                "init-y": $("#init-y-"+ID).val(),
                "epsg": $('#epsg-'+ID).val()}
            ]}

            data = ['_row', '_column']

            paramsGrid['schema'] = data
            paramsGrid['parameters'][0]['schema'] = data
            
            passSchemaToEdgeConnected(ID, listLabel, data, context.canvas)
            
            isAlreadyInCanvas(jsonParams, paramsGrid, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
            
            icon.setColor('#2d6a4f')
                    
            $('#dialog-create-grid-'+ID).modal('hide')
        });
    },
    
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
        var label1 =new draw2d.shape.basic.Label({
            text: gettext('Input')+' (Op.)',
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:10, top:3, right:10, bottom:5},
            fontColor:"#111111",
         resizeable:true
        });

	   	 var label2 =new draw2d.shape.basic.Label({
	   	     text: gettext('Output'),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:40, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
	   	     resizeable:true
	   	 });

        var input1 = label1.createPort("input");
        input1.setName("input_"+label1.id);

        var output = label2.createPort("output");
        output.setName("output_"+label2.id);

	    if($.isNumeric(optionalIndex)){
            this.add(label1, null, optionalIndex+1);
            this.add(label2, null, optionalIndex+1);
	    }
	    else{
            this.add(label1);
            this.add(label2);

        }
         
        listLabel.push([this.id, [input1.name], [output.name]])

	    return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }

});

////////////////////////////////////////////////  TRANSFORMERS /////////////////////////////////////////////////////////
//// JOIN ////

trans_Join = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Join",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext('Join'), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-join-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Join'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Main table attribute:')+'</label>'+
                                    '<select class="form-control" id="attr1-'+ID+'"> </select>'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Secondary table attribute:')+'</label>'+
                                    '<select class="form-control" id="attr2-'+ID+'"> </select>'+
                                '</div>'+
                            '</div>'+
                            '<div style="margin-top:8px; text-align:right">'+
                                '<button type="button" class="btn btn-default btn-sm" id="add-'+ID+'"><i class="fa fa-plus" aria-hidden="true"></i></button>'+
                                '<button type="button" class="btn btn-default btn-sm" id="quit-'+ID+'"><i class="fa fa-minus" aria-hidden="true"></i></button>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<input id="attr-1-'+ID+'" type="text" size="40" value="" class="form-control" pattern="[A-Za-z]{3}">'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<input id="attr-2-'+ID+'" type="text" size="40" value="" class="form-control" pattern="[A-Za-z]{3}">'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="join-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        $('#attr-1-'+ID).attr('disabled', true)
        $('#attr-2-'+ID).attr('disabled', true)
        
        $( "#add-"+ID ).click(function() {

            if ($("#attr-1-"+ID).val()=='' && $("#attr-2-"+ID).val()==''){
                $("#attr-1-"+ID).val($("#attr1-"+ID).val())
                $("#attr-2-"+ID).val($("#attr2-"+ID).val())
            }else{
                $("#attr-1-"+ID).val($("#attr-1-"+ID).val() +' '+ $("#attr1-"+ID).val())
                $("#attr-2-"+ID).val($("#attr-2-"+ID).val() +' ' +$("#attr2-"+ID).val())
            }

          });

          $( "#quit-"+ID ).click(function() {
            
            at1 = $("#attr-1-"+ID).val().split(" ")
            at1.pop()
            at1 = at1.join(" ")
            
            at2 = $("#attr-2-"+ID).val().split(" ")
            at2.pop()
            at2 = at2.join(" ")

            $("#attr-1-"+ID).val(at1)
            $("#attr-2-"+ID).val(at2)


          });
        
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge

                    refillSelectPreserving($('#attr1-'+ID), schemaEdge[0], getStoredParamValue(ID, 'attr1'))
                    refillSelectPreserving($('#attr2-'+ID), schemaEdge[1], getStoredParamValue(ID, 'attr2'))
                }

            },100);

            $('#dialog-join-'+ID).modal('show')

        });

        $('#join-accept-'+ID).click(function() {
            //importante el orden de estos parametros, los mismos que en el formulario
            var paramsJoin = {"id": ID,
            "parameters": [
                {"attr1": $('#attr1-'+ID).val(),
                "attr2": $('#attr2-'+ID).val(),
                "attr-1": $('#attr-1-'+ID).val(),
                "attr-2": $('#attr-2-'+ID).val(),
                "schemas": schemaEdge}
            ]}

            paramsJoin['schema-old'] = schemaEdge

            if (Array.isArray(schemaEdge[0])){
                
                chars = schemaEdge[0].concat(schemaEdge[1])

                let unique = chars.filter((c, index) => {
                    return chars.indexOf(c) === index;
                });

                schemaMod = [unique, schemaEdge[0],schemaEdge[1]]
            }
            else{
                schemaMod = [...schemaEdge]
            }

            paramsJoin['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsJoin, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-join-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext('Input Main'),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext('Input Sec.'),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:10, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label3 =new draw2d.shape.basic.Label({
            text: gettext('Join'),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label4 =new draw2d.shape.basic.Label({
            text: gettext("Main Not Used"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label5 =new draw2d.shape.basic.Label({
            text: gettext("Sec. Not Used"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var input1 = label1.createPort("input");
        input1.setName("input_"+label1.id);

        var input2 = label2.createPort("input");
        input2.setName("input_"+label2.id);

	    var output1= label3.createPort("output");
        output1.setName("output_"+label3.id);

	    var output2= label4.createPort("output");
        output2.setName("output_"+label4.id);

	    var output3= label5.createPort("output");
        output3.setName("output_"+label5.id);

	    if($.isNumeric(optionalIndex)){
            this.add(label1, null, optionalIndex+1);
            this.add(label2, null, optionalIndex+1);
            this.add(label3, null, optionalIndex+1);
            this.add(label4, null, optionalIndex+1);
            this.add(label5, null, optionalIndex+1);
	    }
	    else{
            this.add(label1);
            this.add(label2);
            this.add(label3);
            this.add(label4);
            this.add(label5);
        }
         
        listLabel.push([this.id, [input1.name, input2.name], [output1.name, output2.name, output3.name]])

	    return label1, label2, label3, label4, label5;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// JOIN ////

trans_NearestNeighbor = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_NearestNeighbor",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext('Nearest Neighbor'), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-neighbor-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Nearest Neighbor'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label form="attr1" class="col-form-label">'+gettext('Group by:')+'</label>'+
                                '<select class="form-control" id="attr-'+ID+'">'+
                                '<option></option>'+
                                '</select>'+
                            '</div>'+
                            '<div>'+
                                '<label form="tol" class="col-form-label">'+gettext('Tolerance')+':</label>'+
                                '<input id="tol-'+ID+'" type="number" value="" min="0" step="0.010" class="form-control" >'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="neighbor-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge

                    refillSelectPreserving($('#attr-'+ID), [' '].concat(schemaEdge[0]), getStoredParamValue(ID, 'attr'))
                }

            },100);

            $('#dialog-neighbor-'+ID).modal('show')

        });

        $('#neighbor-accept-'+ID).click(function() {
            //importante el orden de estos parametros, los mismos que en el formulario
            var paramsNeighbor = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val(),
                "tol": $('#tol-'+ID).val()}
            ]}

            paramsNeighbor['schema-old'] = schemaEdge

            if (Array.isArray(schemaEdge[0])){
                
                chars = schemaEdge[0].concat(schemaEdge[1])

                let unique = chars.filter((c, index) => {
                    return chars.indexOf(c) === index;
                });

                unique.push('_distance')

                schemaMod = [unique, schemaEdge[0],schemaEdge[1]]
            }
            else{
                schemaMod = [...schemaEdge]
            }

            paramsNeighbor['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsNeighbor, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-neighbor-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext('Input Main'),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext('Input Sec.'),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:10, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label3 =new draw2d.shape.basic.Label({
            text: gettext('Matched'),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label4 =new draw2d.shape.basic.Label({
            text: gettext("Main Not Used"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label5 =new draw2d.shape.basic.Label({
            text: gettext("Sec. Not Used"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var input1 = label1.createPort("input");
        input1.setName("input_"+label1.id);

        var input2 = label2.createPort("input");
        input2.setName("input_"+label2.id);

	    var output1= label3.createPort("output");
        output1.setName("output_"+label3.id);

	    var output2= label4.createPort("output");
        output2.setName("output_"+label4.id);

	    var output3= label5.createPort("output");
        output3.setName("output_"+label5.id);

	    if($.isNumeric(optionalIndex)){
            this.add(label1, null, optionalIndex+1);
            this.add(label2, null, optionalIndex+1);
            this.add(label3, null, optionalIndex+1);
            this.add(label4, null, optionalIndex+1);
            this.add(label5, null, optionalIndex+1);
	    }
	    else{
            this.add(label1);
            this.add(label2);
            this.add(label3);
            this.add(label4);
            this.add(label5);
        }
         
        listLabel.push([this.id, [input1.name, input2.name], [output1.name, output2.name, output3.name]])

	    return label1, label2, label3, label4, label5;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// COMPARE ROWS ////

trans_CompareRows = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_CompareRows",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext('Compare Rows'), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-compare-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Compare Rows'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label form="attr" class="col-form-label">'+gettext('Attribute:')+'</label>'+
                                '<select class="form-control" id="attr-'+ID+'"> </select>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="compare-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                   
                    refillSelectPreserving($('#attr-'+ID), schema[0], getStoredParamValue(ID, 'attr'))
                }

            },100);

            $('#dialog-compare-'+ID).modal('show')

        });

        $('#compare-accept-'+ID).click(function() {

            var paramsCompare = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val(),
                }
            ]}

            paramsCompare['schema-old'] = schemaEdge

            if (Array.isArray(schemaEdge[0])){
                schemaMod = [schemaEdge[0], schemaEdge[0], schemaEdge[0], schemaEdge[1]]
            }
            else{
                schemaMod = [...schemaEdge]
            }

            paramsCompare['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsCompare, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-compare-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext('Input Main'),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext('Input to comp.'),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:10, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label3 =new draw2d.shape.basic.Label({
            text: gettext('Equals'),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label4 =new draw2d.shape.basic.Label({
            text: gettext("News"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label5 =new draw2d.shape.basic.Label({
            text: gettext("Changes"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label6 =new draw2d.shape.basic.Label({
            text: gettext("Comp. Not Used"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var input1 = label1.createPort("input");
        input1.setName("input_"+label1.id);

        var input2 = label2.createPort("input");
        input2.setName("input_"+label2.id);

	    var output1= label3.createPort("output");
        output1.setName("output_"+label3.id);

	    var output2= label4.createPort("output");
        output2.setName("output_"+label4.id);

	    var output3= label5.createPort("output");
        output3.setName("output_"+label5.id);
    
        var output4= label6.createPort("output");
        output4.setName("output_"+label6.id);

	    if($.isNumeric(optionalIndex)){
            this.add(label1, null, optionalIndex+1);
            this.add(label2, null, optionalIndex+1);
            this.add(label3, null, optionalIndex+1);
            this.add(label4, null, optionalIndex+1);
            this.add(label5, null, optionalIndex+1);
            this.add(label6, null, optionalIndex+1);
	    }
	    else{
            this.add(label1);
            this.add(label2);
            this.add(label3);
            this.add(label4);
            this.add(label5);
            this.add(label6);
        }
         
        listLabel.push([this.id, [input1.name, input2.name], [output1.name, output2.name, output3.name, output4.name]])

	    return label1, label2, label3, label4, label5, label6;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// REMOVE ATTRIBUTE ////

trans_RemoveAttr = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_RemoveAttr",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Remove Attribute"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

      var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        //adding dialog for choosing parameters of the transformer
        $('#canvas-parent').append('<div id="dialog-remove-attr-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Remove Attribute'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<label form="attr" class="col-form-label">'+gettext('Attribute to remove:')+'</label>'+
                            '<select class="form-control" size="8" multiple  id="attr-'+ID+'"> </select>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="remove-attr-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

       

        icon.on("click", function(){

            setTimeout(function(){
                
                try{
                    // if it's not the first time opening parameters dialog
                    //json figure task will has already the schemas
                    //old is the schema that came from the edge
                    //the other one is result schema depending of parameters chosen
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                //get schema from the edge
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                //if edge schema and old schema is not the same is the first time you open parameters or
                //something was changed in the edge so we hace to create a new schema option
                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                }

            },100);

            $('#dialog-remove-attr-'+ID).modal('show')

        });

        $('#remove-attr-accept-'+ID).click(function() {

            //parameters selected to json
            var paramsRemove = {"id": ID,
            "parameters": [
            {"attr": $('#attr-'+ID).val()}
            ]}

            //schema handling depending the parameters chosen
            //this case we remove an attribute
            schemaMod =[...schemaEdge]
            //schemaMod.splice($('#attr-'+ID).prop('selectedIndex'), 1)
            
            for (oa = 0; oa < $('#attr-'+ID).val().length; oa++){
                
                _Attr = $('#attr-'+ID).val()[oa]
                
                schemaMod.splice(schemaMod.indexOf(_Attr), 1)

            }
            
            //updating schema-old and schema parameters in json
            paramsRemove['schema-old'] = schemaEdge
            paramsRemove['schema'] = schemaMod

            //add the schema to a later edge if it exists
            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            
            //check if parameters are already in json canvas
            isAlreadyInCanvas(jsonParams, paramsRemove, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            //set red color to another in order to know if parameters are checked
            icon.setColor('#4682B4')
            
            $('#dialog-remove-attr-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// RENAME ATTRIBUTE ////

trans_RenameAttr = draw2d.shape.layout.VerticalLayout.extend({

    NAME: "trans_RenameAttr",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Rename Attribute"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-rename-attr-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext("Rename Attribute"))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Attribute to rename:')+'</label>'+
                                '<select class="form-control" size="8" multiple id="old-attr-'+ID+'"> </select>'+
                            '</div>'+
                            '<div>'+
                            '<label class="col-form-label">'+gettext('New name:')+'</label>'+
                                '<input id="new-attr-'+ID+'" type="text" size="40" value="" class="form-control" pattern="[A-Za-z]{3}" placeholder="'+gettext('New name')+'">'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="rename-attr-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

        icon.on("click", function(){

            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#old-attr-'+ID), schema, getStoredParamValue(ID, 'old-attr'))
                }

            },100);

            $('#dialog-rename-attr-'+ID).modal('show')

        });

        $('#rename-attr-accept-'+ID).click(function() {

            var paramsRename = {"id": ID,
            "parameters": [
                {"old-attr": $('#old-attr-'+ID).val(),
                "new-attr": $('#new-attr-'+ID).val() }
            ]}

            schemaMod =[...schemaEdge]
            
            for (oa = 0; oa < $('#old-attr-'+ID).val().length; oa++){
                
                oldAttr = $('#old-attr-'+ID).val()[oa]

                newAttr = $('#new-attr-'+ID).val().split(" ")[oa]
                
                schemaMod.splice(schemaMod.indexOf(oldAttr), 1, newAttr)

            }
            
            paramsRename['schema-old'] = schemaEdge
            paramsRename['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsRename, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-rename-attr-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
	     }

         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// CONCATENATE ATTRIBUTES ////

trans_ConcatAttr = draw2d.shape.layout.VerticalLayout.extend({

    NAME: "trans_ConcatAttr",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Concatenate Attr."), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-concat-attr-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext("Concatenate Attributes"))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Attributes to concatenate:')+'</label>'+
                                '<select class="form-control" size="8" multiple id="attr-'+ID+'"> </select>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">'+gettext('New attribute name:')+'</label>'+
                                    '<input id="new-attr-'+ID+'" type="text" size="40" value="" class="form-control" pattern="[A-Za-z]{3}" placeholder="'+gettext('New attribute name')+'">'+
                                '</div>'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Separator (opt.):')+'</label>'+
                                    '<input id="separator-'+ID+'" type="text" value="" class="form-control" pattern="[A-Za-z]{3}" placeholder="'+gettext('Separator')+'">'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="concat-attr-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

        icon.on("click", function(){

            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                }

            },100);

            $('#dialog-concat-attr-'+ID).modal('show')

        });

        $('#concat-attr-accept-'+ID).click(function() {

            var paramsConcat = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val(),
                "new-attr": $('#new-attr-'+ID).val(),
                "separator": $('#separator-'+ID).val() }
            ]}

            schemaMod =[...schemaEdge]
            
            schemaMod.push($('#new-attr-'+ID).val())

            paramsConcat['schema-old'] = schemaEdge
            paramsConcat['schema'] = schemaMod


            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsConcat, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-concat-attr-'+ID).modal('hide')

        });

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
	     }

         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// AI TEXT ////

trans_AIText = draw2d.shape.layout.VerticalLayout.extend({

    NAME: "trans_AIText",

    init : function(attr)
    {
        this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));

        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("AI Text"),
            stroke:1,
            fontColor:"#ffffff",
            bold:true,
            bgColor:"#c9a227",
            radius: this.getRadius(),
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });

        var icon = new draw2d.shape.icon.Gear({
            minWidth:13,
            minHeight:13,
            width:13,
            height:13,
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        function parseAITextAttrTokens(text) {
            return String(text || '').split(/[\n\r,;|]+/).map(function(part) {
                return part.trim()
            }).filter(Boolean)
        }

        function inputSchemaNames() {
            var cols = Array.isArray(schemaEdge) ? schemaEdge : []
            return cols.map(function(col) {
                return (typeof col === 'string') ? col : (col && col.name)
            }).filter(Boolean)
        }

        var resolvedAIText = {
            attr: [],
            mode: 'auto'
        }
        var newAttrsState = []

        $('#canvas-parent').append('<div id="dialog-ai-text-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext("AI Text"))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<p class="help-block">'+gettext('You can Accept with incomplete options (ports stay available). Instruction and suggested attributes are needed to run, not to Accept. Distinct value combinations are sent to the language model; unresolved values stay empty.')+'</p>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Instruction:')+'</label>'+
                                '<div id="ai-text-chips-'+ID+'" style="margin-bottom:6px"></div>'+
                                '<textarea id="instruction-'+ID+'" rows="4" class="form-control" placeholder="'+gettext('e.g. translate the name field to English and Portuguese (_en, _pt)')+'"></textarea>'+
                            '</div>'+
                            '<div style="margin-top:10px">'+
                                '<label class="col-form-label">'+gettext('New attributes:')+'</label>'+
                                '<div id="ai-text-new-attrs-box-'+ID+'" class="form-control" style="min-height:38px;height:auto;cursor:text;padding:4px 6px">'+
                                    '<span id="ai-text-new-attrs-chips-'+ID+'"></span>'+
                                    '<input type="text" id="ai-text-new-attr-input-'+ID+'" class="ai-text-tag-input" placeholder="'+gettext('Type a name and press Enter')+'" style="border:0;outline:0;box-shadow:none;width:140px;max-width:100%;padding:2px 4px;margin:2px 0;background:transparent">'+
                                '</div>'+
                                '<p class="help-block" style="margin-bottom:6px">'+gettext('Press Enter to add. Click × to remove.')+'</p>'+
                                '<button type="button" class="btn btn-default btn-sm" id="ai-text-suggest-'+ID+'"><i class="fa fa-magic"></i> '+gettext('Suggest')+'</button>'+
                                '<p class="help-block" id="ai-text-suggest-status-'+ID+'"></p>'+
                                '<p class="help-block" id="ai-text-resolved-'+ID+'"></p>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="ai-text-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        function renderAITextChips() {
            var aiTextChips = [
                {label: gettext('Translate'), text: gettext('Translate to English and Portuguese; new fields _en and _pt')},
                {label: gettext('Normalize'), text: gettext('Normalize spelling, abbreviations and format')},
                {label: gettext('Classify'), text: gettext('Classify into categories A, B, C')},
                {label: gettext('Extract data'), text: gettext('Extract the code, date or amount mentioned in the text')},
                {label: gettext('Summarize'), text: gettext('Summarize in at most 15 words')}
            ]
            var $chips = $('#ai-text-chips-'+ID).empty()
            aiTextChips.forEach(function(chip) {
                var $btn = $('<button type="button" class="btn btn-default btn-xs" style="margin:0 4px 4px 0"></button>')
                    .html('<i class="fa fa-lightbulb-o"></i> ')
                    .append(document.createTextNode(chip.label))
                    .attr('title', chip.text)
                $btn.on('click', function() {
                    $('#instruction-'+ID).val(chip.text).trigger('input')
                })
                $chips.append($btn)
            })
        }
        renderAITextChips()

        function normalizeNewAttrName(name) {
            return String(name || '').trim().replace(/\s+/g, '_')
        }

        function getNewAttrs() {
            return newAttrsState.slice()
        }

        function renderNewAttrChips() {
            var $box = $('#ai-text-new-attrs-chips-'+ID).empty()
            newAttrsState.forEach(function(name, index) {
                var $chip = $(
                    '<span class="label label-info" style="display:inline-block;margin:2px;padding:5px 8px;font-size:12px;font-weight:normal">'+
                        '<span class="ai-text-tag-label"></span> '+
                        '<a href="#" class="ai-text-tag-remove" style="color:#fff;margin-left:4px;text-decoration:none"><i class="fa fa-times"></i></a>'+
                    '</span>'
                )
                $chip.find('.ai-text-tag-label').text(name)
                $chip.find('.ai-text-tag-remove').on('click', function(ev) {
                    ev.preventDefault()
                    newAttrsState.splice(index, 1)
                    renderNewAttrChips()
                })
                $box.append($chip)
            })
        }

        function addNewAttrNames(names) {
            var changed = false
            ;(names || []).forEach(function(raw) {
                var name = normalizeNewAttrName(raw)
                if (!name) {
                    return
                }
                var exists = newAttrsState.some(function(n) {
                    return n.toLowerCase() === name.toLowerCase()
                })
                if (!exists) {
                    newAttrsState.push(name)
                    changed = true
                }
            })
            if (changed) {
                renderNewAttrChips()
            }
            return changed
        }

        function setNewAttrs(names) {
            newAttrsState = []
            addNewAttrNames(names)
            if (!names || !names.length) {
                renderNewAttrChips()
            }
        }

        function commitNewAttrInput() {
            var $input = $('#ai-text-new-attr-input-'+ID)
            var tokens = parseAITextAttrTokens($input.val())
            if (tokens.length) {
                addNewAttrNames(tokens)
                $input.val('')
            }
        }

        $('#ai-text-new-attrs-box-'+ID).on('click', function() {
            $('#ai-text-new-attr-input-'+ID).focus()
        })
        $('#ai-text-new-attr-input-'+ID).on('keydown', function(ev) {
            if (ev.key === 'Enter' || ev.keyCode === 13 || ev.key === ',' || ev.keyCode === 188) {
                ev.preventDefault()
                commitNewAttrInput()
                return
            }
            if ((ev.key === 'Backspace' || ev.keyCode === 8) && !$(this).val() && newAttrsState.length) {
                newAttrsState.pop()
                renderNewAttrChips()
            }
        })
        $('#ai-text-new-attr-input-'+ID).on('blur', function() {
            commitNewAttrInput()
        })

        function showResolvedHelp() {
            var parts = []
            if (resolvedAIText.attr && resolvedAIText.attr.length) {
                parts.push(gettext('Source columns:') + ' ' + resolvedAIText.attr.join(', '))
            }
            if (resolvedAIText.mode) {
                parts.push(gettext('Task:') + ' ' + resolvedAIText.mode)
            }
            $('#ai-text-resolved-'+ID).text(parts.join(' · '))
        }

        function applyAITextSuggestion(resp) {
            if (!resp) {
                return
            }
            if (Array.isArray(resp.attr)) {
                resolvedAIText.attr = resp.attr.filter(Boolean)
            }
            if (resp.mode) {
                resolvedAIText.mode = resp.mode
            }
            var names = resp['new-attrs'] || resp.new_attrs
            if (Array.isArray(names) && names.length) {
                setNewAttrs(names)
            }
            showResolvedHelp()
        }

        function requestAITextSuggest(done, fail) {
            var instruction = ($('#instruction-'+ID).val() || '').trim()
            if (!instruction) {
                alert(gettext('Detail the instruction (what to do with the text).'))
                if (fail) {
                    fail()
                }
                return
            }
            commitNewAttrInput()
            var status = $('#ai-text-suggest-status-'+ID)
            status.text(gettext('Suggesting…'))
            $('#ai-text-suggest-'+ID).prop('disabled', true)
            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_ai_text_suggest/',
                contentType: 'application/json',
                data: JSON.stringify({
                    instruction: instruction,
                    input_schema: inputSchemaNames(),
                    // No reenviar chips viejos: Sugerir parte de la instrucción actual
                    'new-attrs': []
                }),
                beforeSend: function(xhr) {
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'))
                },
                success: function(resp) {
                    applyAITextSuggestion(resp)
                    status.text(gettext('Suggestion ready. You can edit the new attributes before accepting.'))
                    if (done) {
                        done(resp)
                    }
                },
                error: function(xhr) {
                    var err = (xhr.responseJSON && xhr.responseJSON.error) || gettext('Could not suggest the attributes.')
                    status.text('')
                    alert(err)
                    if (fail) {
                        fail(err)
                    }
                },
                complete: function() {
                    $('#ai-text-suggest-'+ID).prop('disabled', false)
                }
            })
        }

        $('#ai-text-suggest-'+ID).on('click', function() {
            requestAITextSuggest()
        })

      var context = this

        icon.on("click", function(){

            setTimeout(function(){
                renderAITextChips()
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{
                    schema=[]
                    schemaOld =[]
                }

                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)
                schema = schemaEdge

                var storedInstruction = getStoredParamValue(ID, 'instruction') || ''
                $('#instruction-'+ID).val(storedInstruction)
                var storedAttrs = getStoredParamValue(ID, 'new-attrs')
                if (Array.isArray(storedAttrs)) {
                    setNewAttrs(storedAttrs)
                } else if (storedAttrs) {
                    setNewAttrs(parseAITextAttrTokens(String(storedAttrs)))
                } else {
                    setNewAttrs([])
                }
                var storedAttr = getStoredParamValue(ID, 'attr')
                if (Array.isArray(storedAttr)) {
                    resolvedAIText.attr = storedAttr.filter(Boolean)
                } else if (storedAttr) {
                    resolvedAIText.attr = [storedAttr]
                } else {
                    resolvedAIText.attr = []
                }
                resolvedAIText.mode = getStoredParamValue(ID, 'mode') || 'auto'
                $('#ai-text-suggest-status-'+ID).text('')
                $('#ai-text-new-attr-input-'+ID).val('')
                showResolvedHelp()

            },100);

            $('#dialog-ai-text-'+ID).modal('show')

        });

        function finishAITextAccept(attr, mode, instruction, newAttrs) {
            var paramsAI = {"id": ID,
            "parameters": [
                {"attr": attr,
                "mode": mode || 'auto',
                "instruction": instruction,
                "new-attrs": newAttrs }
            ]}

            schemaMod =[...schemaEdge]
            for (var i = 0; i < newAttrs.length; i++) {
                if (newAttrs[i] && schemaMod.indexOf(newAttrs[i]) === -1) {
                    schemaMod.push(newAttrs[i])
                }
            }

            paramsAI['schema-old'] = schemaEdge
            paramsAI['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsAI, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor(ETL_NODE_STYLE.ai.gear)

            $('#dialog-ai-text-'+ID).modal('hide')
        }

        $('#ai-text-accept-'+ID).click(function() {
            // Aceptar suave: se puede guardar a medias (instrucción / attrs / new-attrs opcionales)
            commitNewAttrInput()
            var instruction = ($('#instruction-'+ID).val() || '').trim()
            var newAttrs = getNewAttrs()
            var attr = resolvedAIText.attr || []
            var mode = resolvedAIText.mode || 'auto'
            finishAITextAccept(attr, mode, instruction, newAttrs)
        });

    },

    /**
     * @method
     * Add an entity to the db shape
     *
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
	     }

         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },

    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },

     setName: function(name)
     {
         this.classLabel.setText(name);

         return this;
     },

     getPersistentAttributes : getPerAttr,

     setPersistentAttributes : function(memento)
     {
         this._super(memento);

         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }

});

//// PROCESS DATA (AI ACTION) ////

trans_AIAction = draw2d.shape.layout.VerticalLayout.extend({

    NAME: "trans_AIAction",

    init : function(attr)
    {
        this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));

        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Process data with AI"),
            stroke:1,
            fontColor:"#ffffff",
            bold:true,
            bgColor:"#c9a227",
            radius: this.getRadius(),
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });

        var icon = new draw2d.shape.icon.Gear({
            minWidth:13,
            minHeight:13,
            width:13,
            height:13,
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))
        this.add(this.classLabel);

        var ID = this.id
        var context = this
        var schemaEdge = []

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-ai-action-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog modal-lg" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext("Process data with AI"))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<p class="help-block">'+gettext('You can Accept with only inputs/outputs set (ports appear then). Each output has its own schema and SQL tab. Instruction and SQL are needed to run, not to Accept.')+'</p>'+
                            '<div class="row">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Number of inputs:')+'</label>'+
                                    '<input type="number" class="form-control" id="inputs-count-'+ID+'" min="1" max="5" step="1" value="1">'+
                                '</div>'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Number of outputs:')+'</label>'+
                                    '<input type="number" class="form-control" id="outputs-count-'+ID+'" min="1" max="10" step="1" value="1">'+
                                '</div>'+
                            '</div>'+
                            '<div style="margin-top:10px">'+
                                '<label class="col-form-label">'+gettext('Instruction:')+'</label>'+
                                '<div id="ai-action-chips-'+ID+'" style="margin-bottom:6px"></div>'+
                                '<textarea id="ai-action-instruction-'+ID+'" rows="3" class="form-control" placeholder="'+gettext('e.g. join parcels with owners on owner_id and also return parcels without an owner (two outputs)')+'"></textarea>'+
                            '</div>'+
                            '<div style="margin-top:10px">'+
                                '<button type="button" class="btn btn-primary btn-sm" id="ai-action-generate-'+ID+'" title="'+gettext('Generate SQL and schemas from the instruction')+'"><i class="fa fa-magic"></i> '+gettext('Generate')+'</button> '+
                                '<button type="button" class="btn btn-default btn-sm" id="ai-action-suggest-from-instr-'+ID+'" title="'+gettext('Suggest inputs, outputs and schemas from the instruction')+'"><i class="fa fa-lightbulb-o"></i> '+gettext('Suggest inputs, outputs and schemas')+'</button>'+
                                '<span id="ai-action-generate-status-'+ID+'" class="help-block" style="display:inline;margin-left:8px"></span>'+
                            '</div>'+
                            '<div style="margin-top:10px">'+
                                '<label class="col-form-label">'+gettext('Outputs (schema + SQL per tab):')+'</label>'+
                                '<p class="help-block" id="ai-action-out-tabs-hint-'+ID+'" style="margin-bottom:4px"></p>'+
                                '<ul class="nav nav-tabs" id="ai-action-out-tabs-'+ID+'" style="margin-bottom:0"></ul>'+
                                '<div id="ai-action-out-panels-'+ID+'" style="border:1px solid #ddd;border-top:none;padding:8px;background:#fafafa">'+
                                    '<label class="col-form-label">'+gettext('Schema:')+'</label>'+
                                    '<div id="ai-action-out-cols-'+ID+'" style="max-height:180px;overflow-y:auto"></div>'+
                                    '<div style="margin-top:6px">'+
                                        '<button type="button" class="btn btn-default btn-sm" id="ai-action-add-col-'+ID+'"><i class="fa fa-plus"></i> '+gettext('Add column')+'</button> '+
                                        '<button type="button" class="btn btn-default btn-sm" id="ai-action-copy-schema-'+ID+'">'+gettext('Reload from input schema')+'</button>'+
                                    '</div>'+
                                    '<div style="margin-top:10px">'+
                                        '<label class="col-form-label">'+gettext('SQL (reviewable):')+'</label>'+
                                        '<textarea id="ai-action-sql-'+ID+'" rows="6" class="form-control"></textarea>'+
                                        '<div style="margin-top:6px">'+
                                            '<button type="button" class="btn btn-default btn-sm" id="ai-action-suggest-schema-'+ID+'" title="'+gettext('Infer schemas by dry-running each output SQL')+'"><i class="fa fa-lightbulb-o"></i> '+gettext('Suggest schemas from SQL')+'</button>'+
                                            '<span id="ai-action-suggest-status-'+ID+'" class="help-block" style="display:inline;margin-left:8px"></span>'+
                                        '</div>'+
                                    '</div>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="ai-action-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        function renderAIActionChips() {
            var aiActionChips = [
                {label: gettext('Match + unmatched'), text: gettext('Join parcels with owners on owner_id and also return parcels without an owner (two outputs)')},
                {label: gettext('Intersect or not'), text: gettext('Keep features that intersect the second layer and also return those that do not (two outputs)')},
                {label: gettext('Enrich'), text: gettext('Add columns from the second input matching on id; keep all rows of the first input')},
                {label: gettext('Custom filter'), text: gettext('Keep only polygon features with area greater than 1000')}
            ]
            var $aiActionChips = $('#ai-action-chips-'+ID).empty()
            aiActionChips.forEach(function(chip) {
                var $btn = $('<button type="button" class="btn btn-default btn-xs" style="margin:0 4px 4px 0"></button>')
                    .html('<i class="fa fa-lightbulb-o"></i> ')
                    .append(document.createTextNode(chip.label))
                    .attr('title', chip.text)
                $btn.on('click', function() {
                    $('#ai-action-instruction-'+ID).val(chip.text).trigger('input')
                })
                $aiActionChips.append($btn)
            })
        }
        renderAIActionChips()

        var AI_ACTION_MAX_INPUTS = 5
        var AI_ACTION_MAX_OUTPUTS = 10
        var outputSchemasState = [[]]
        var sqlsState = ['']
        var activeOutTab = 0

        function aiActionColTypes(selected) {
            var types = ['text', 'integer', 'double', 'geometry', 'boolean']
            return types.map(function(t) {
                return '<option value="'+t+'"'+(t === selected ? ' selected' : '')+'>'+t+'</option>'
            }).join('')
        }

        function normalizeSchemaBlock(schema) {
            if (!schema || !schema.length) {
                return []
            }
            var out = []
            var seen = {}
            schema.forEach(function(col) {
                var name = (typeof col === 'string') ? col : (col && col.name)
                var type = (typeof col === 'object' && col && col.type) ? col.type : 'text'
                name = (name || '').trim()
                if (!name || /^_placeholder/i.test(name)) {
                    return
                }
                var key = name.toLowerCase()
                var n = (seen[key] || 0) + 1
                seen[key] = n
                if (n > 1) {
                    var candidate = name + '_' + n
                    while (seen[candidate.toLowerCase()]) {
                        n += 1
                        seen[key] = n
                        candidate = name + '_' + n
                    }
                    name = candidate
                    seen[name.toLowerCase()] = 1
                }
                out.push({name: name, type: type || 'text'})
            })
            return out
        }

        function clampCount(raw, max) {
            var n = parseInt(raw, 10)
            if (!isFinite(n) || n < 1) {
                return 1
            }
            if (n > max) {
                return max
            }
            return n
        }

        function countToken(token, wordMap) {
            if (/^\d+$/.test(token)) {
                return parseInt(token, 10)
            }
            return wordMap[token] || 0
        }

        function parseInputsFromInstruction(instruction) {
            var text = (instruction || '').toLowerCase()
            if (!text) {
                return 0
            }
            var wordMap = {
                dos: 2, two: 2, tres: 3, three: 3, cuatro: 4, four: 4,
                cinco: 5, five: 5
            }
            var inferred = 0
            var match = text.match(/\b(dos|tres|cuatro|cinco|two|three|four|five|\d+)\s+(tablas?|entradas?|inputs?|capas?|layers?|datasets?|fuentes?)\b/)
            if (match) {
                inferred = Math.max(inferred, countToken(match[1], wordMap))
            }
            if (/\b(join|inner\s+join|left\s+join|right\s+join|full\s+join|uni[oó]n|unir|cruzar|combinar|merge|emparejar|relacionar)\b/.test(text)) {
                inferred = Math.max(inferred, 2)
            }
            if (/\binput[_\s-]*2\b/.test(text) || /\bentrada\s*2\b/.test(text)) {
                inferred = Math.max(inferred, 2)
            }
            return inferred > 0 ? clampCount(inferred, AI_ACTION_MAX_INPUTS) : 0
        }

        function parseOutputsFromInstruction(instruction) {
            var text = (instruction || '').toLowerCase()
            if (!text) {
                return 0
            }
            var inferred = 0
            var wordMap = {
                dos: 2, two: 2, tres: 3, three: 3, cuatro: 4, four: 4,
                cinco: 5, five: 5, seis: 6, six: 6, siete: 7, seven: 7,
                ocho: 8, eight: 8, nueve: 9, nine: 9, diez: 10, ten: 10
            }
            var match = text.match(/\b(dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|two|three|four|five|six|seven|eight|nine|ten|\d+)\s+salidas?\b/)
                || text.match(/\b(dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|two|three|four|five|six|seven|eight|nine|ten|\d+)\s+outputs?\b/)
            if (match) {
                inferred = countToken(match[1], wordMap)
            }
            if (/\bsalida\s*2\b/.test(text) || /\boutput\s*2\b/.test(text)
                    || /una\s+con[\s\S]+y\s+otra\s+con/.test(text)
                    || /one\s+with[\s\S]+and\s+(another|the\s+other)\s+with/.test(text)) {
                inferred = Math.max(inferred, 2)
            }
            if (inferred < 1 && parseInputsFromInstruction(instruction) >= 2
                    && /\b(join|inner\s+join|left\s+join|right\s+join|full\s+join|uni[oó]n|unir|cruzar|combinar|merge)\b/.test(text)) {
                inferred = 1
            }
            return inferred > 0 ? clampCount(inferred, AI_ACTION_MAX_OUTPUTS) : 0
        }

        function inputSchemasHaveColumns(blocks) {
            if (!Array.isArray(blocks)) {
                return false
            }
            for (var b = 0; b < blocks.length; b++) {
                var cols = blocks[b] || []
                for (var i = 0; i < cols.length; i++) {
                    var col = cols[i]
                    var name = (typeof col === 'string') ? col : (col && (col.name || col.column))
                    if (name) {
                        return true
                    }
                }
            }
            return false
        }

        function inferOutputsFromInstruction(instruction, declared) {
            declared = clampCount(declared, AI_ACTION_MAX_OUTPUTS)
            var inferred = parseOutputsFromInstruction(instruction)
            if (!inferred) {
                return declared
            }
            return clampCount(Math.max(declared, inferred), AI_ACTION_MAX_OUTPUTS)
        }

        function applySuggestedOutputsCount(count) {
            count = clampCount(count, AI_ACTION_MAX_OUTPUTS)
            $('#outputs-count-'+ID).val(count)
            // skipPersist: no pisar el estado recién sugerido con el DOM viejo de la pestaña activa
            renderOutTabs(count, true)
            return count
        }

        function schemasForGenerate(count) {
            var blocks = []
            var i
            if (Array.isArray(schemaEdge) && Array.isArray(schemaEdge[0])) {
                for (i = 0; i < count; i++) {
                    blocks.push(schemaEdge[i] || [])
                }
            } else {
                blocks.push(Array.isArray(schemaEdge) ? schemaEdge : [])
                for (i = 1; i < count; i++) {
                    blocks.push([])
                }
            }
            return blocks
        }

        function incomingColumnList() {
            // Une las columnas de todas las entradas declaradas (sin duplicar por nombre)
            var count = clampCount($('#inputs-count-'+ID).val(), AI_ACTION_MAX_INPUTS)
            var blocks = schemasForGenerate(count)
            var seen = {}
            var rows = []
            for (var b = 0; b < blocks.length; b++) {
                var cols = blocks[b] || []
                for (var i = 0; i < cols.length; i++) {
                    var col = cols[i]
                    var name = (typeof col === 'string') ? col : (col && col.name)
                    if (!name) {
                        continue
                    }
                    var key = String(name).toLowerCase()
                    if (seen[key]) {
                        continue
                    }
                    seen[key] = true
                    rows.push({
                        name: name,
                        type: (col && typeof col === 'object' && col.type) ? col.type : 'text'
                    })
                }
            }
            return rows
        }

        var aiActionSqlEditorId = 'ai-action-sql-'+ID

        function ensureAIActionSqlEditor() {
            if (typeof window.initEtlSqlEditor === 'function' && !(window.etlSqlEditors && window.etlSqlEditors[aiActionSqlEditorId])) {
                window.initEtlSqlEditor(aiActionSqlEditorId, 'postgres')
            }
            if (typeof window.refreshEtlSqlEditor === 'function') {
                window.refreshEtlSqlEditor(aiActionSqlEditorId)
            }
        }

        function persistActiveTabSql() {
            var value = (typeof window.getEtlSqlEditorValue === 'function')
                ? window.getEtlSqlEditorValue(aiActionSqlEditorId)
                : ($('#ai-action-sql-'+ID).val() || '')
            sqlsState[activeOutTab] = value || ''
            return sqlsState[activeOutTab]
        }

        function renderActiveTabSql() {
            var value = sqlsState[activeOutTab] || ''
            if (typeof window.setEtlSqlEditorValue === 'function') {
                window.setEtlSqlEditorValue(aiActionSqlEditorId, value)
            } else {
                $('#ai-action-sql-'+ID).val(value)
            }
            if (typeof window.refreshEtlSqlEditor === 'function') {
                window.refreshEtlSqlEditor(aiActionSqlEditorId)
            }
        }

        function persistActiveTabCols() {
            persistActiveTabSql()
            var rows = []
            $('#ai-action-out-cols-'+ID+' .ai-action-col-row').each(function() {
                var name = ($(this).find('.ai-action-col-name').val() || '').trim()
                var type = $(this).find('.ai-action-col-type').val() || 'text'
                if (name) {
                    rows.push({name: name, type: type})
                }
            })
            outputSchemasState[activeOutTab] = rows
            return rows
        }

        function addOutputColRow(name, type) {
            var row = $('<div class="ai-action-col-row row" style="margin-top:4px">'+
                '<div class="col-md-6"><input type="text" class="form-control ai-action-col-name" placeholder="'+gettext('column name')+'"></div>'+
                '<div class="col-md-4"><select class="form-control ai-action-col-type">'+aiActionColTypes(type || 'text')+'</select></div>'+
                '<div class="col-md-2"><button type="button" class="btn btn-default btn-sm ai-action-col-remove"><i class="fa fa-minus"></i></button></div>'+
                '</div>')
            if (name) {
                row.find('.ai-action-col-name').val(name)
            }
            $('#ai-action-out-cols-'+ID).append(row)
        }

        function renderActiveTabCols() {
            var schema = outputSchemasState[activeOutTab] || []
            $('#ai-action-out-cols-'+ID).empty()
            if (!schema.length) {
                addOutputColRow('', 'text')
                return
            }
            schema.forEach(function(col) {
                addOutputColRow(col.name, col.type || 'text')
            })
        }

        function renderOutTabs(count, skipPersist) {
            // Al cargar desde params el DOM aún está vacío/viejo: no pisar el estado
            if (!skipPersist) {
                persistActiveTabCols()
            }
            count = clampCount(count, AI_ACTION_MAX_OUTPUTS)
            while (outputSchemasState.length < count) {
                outputSchemasState.push([])
            }
            if (outputSchemasState.length > count) {
                outputSchemasState = outputSchemasState.slice(0, count)
            }
            while (sqlsState.length < count) {
                // Nuevas salidas vacías: no clonar SQL (evitar que «Sugerir» cuente copias)
                sqlsState.push('')
            }
            if (sqlsState.length > count) {
                sqlsState = sqlsState.slice(0, count)
            }
            if (activeOutTab >= count) {
                activeOutTab = count - 1
            }
            var $tabs = $('#ai-action-out-tabs-'+ID).empty()
            for (var i = 0; i < count; i++) {
                var $li = $('<li role="presentation"></li>')
                if (i === activeOutTab) {
                    $li.addClass('active')
                }
                $li.append(
                    $('<a href="#"></a>').text(gettext('Output') + ' ' + (i + 1)).attr('data-out-index', i)
                )
                $tabs.append($li)
            }
            var $hint = $('#ai-action-out-tabs-hint-'+ID)
            if (count > 1) {
                $hint.text(gettext('Each tab has its own schema and SELECT. Switch tabs to review every output.'))
            } else {
                $hint.text(gettext('If the instruction asks for several outputs, Generate will create more tabs automatically.'))
            }
            renderActiveTabCols()
            renderActiveTabSql()
        }

        function isSchemaBlockList(value) {
            // [[ {name,type}, … ], …]  (un bloque por salida)
            return Array.isArray(value) && value.length > 0 && Array.isArray(value[0])
        }

        function isFlatColumnList(value) {
            // [ {name,type}, … ] o [ 'col', … ]
            if (!Array.isArray(value) || !value.length || Array.isArray(value[0])) {
                return false
            }
            var first = value[0]
            return typeof first === 'string' || (first && typeof first === 'object' && (first.name || first.column))
        }

        function loadStoredSqls(outCount) {
            var multi = getStoredParamValue(ID, 'sqls')
            var single = getStoredParamValue(ID, 'sql') || ''
            sqlsState = []
            if (Array.isArray(multi) && multi.length) {
                for (var i = 0; i < outCount; i++) {
                    sqlsState.push(typeof multi[i] === 'string' ? multi[i] : (single || ''))
                }
            } else {
                for (var j = 0; j < outCount; j++) {
                    sqlsState.push(single || '')
                }
            }
            sqlsState = sqlsState.slice(0, outCount)
            while (sqlsState.length < outCount) {
                sqlsState.push(single || '')
            }
        }

        function loadStoredSchemas(outCount) {
            var multi = getStoredParamValue(ID, 'output_schemas')
            var single = getStoredParamValue(ID, 'output_schema')
            var incoming = incomingColumnList()
            outputSchemasState = []
            if (isSchemaBlockList(multi)) {
                for (var i = 0; i < outCount; i++) {
                    outputSchemasState.push(normalizeSchemaBlock(multi[i] || []))
                }
            } else if (isSchemaBlockList(single)) {
                for (var j = 0; j < outCount; j++) {
                    outputSchemasState.push(normalizeSchemaBlock(single[j] || []))
                }
            } else if (isFlatColumnList(single)) {
                var shared = normalizeSchemaBlock(single)
                for (var k = 0; k < outCount; k++) {
                    outputSchemasState.push(shared.slice())
                }
            } else if (isFlatColumnList(multi)) {
                var sharedMulti = normalizeSchemaBlock(multi)
                for (var m = 0; m < outCount; m++) {
                    outputSchemasState.push(sharedMulti.slice())
                }
            } else {
                for (var n = 0; n < outCount; n++) {
                    outputSchemasState.push(incoming.slice())
                }
            }
            while (outputSchemasState.length < outCount) {
                outputSchemasState.push(incoming.slice())
            }
            outputSchemasState = outputSchemasState.slice(0, outCount)
            loadStoredSqls(outCount)
            activeOutTab = 0
            renderOutTabs(outCount, true)
        }

        $('#ai-action-out-tabs-'+ID).on('click', 'a', function(ev) {
            ev.preventDefault()
            persistActiveTabCols()
            activeOutTab = parseInt($(this).attr('data-out-index'), 10) || 0
            $('#ai-action-out-tabs-'+ID+' li').removeClass('active')
            $(this).parent().addClass('active')
            renderActiveTabCols()
            renderActiveTabSql()
        })

        $('#outputs-count-'+ID).on('change input', function() {
            var outCount = clampCount($(this).val(), AI_ACTION_MAX_OUTPUTS)
            $(this).val(outCount)
            renderOutTabs(outCount)
        })

        function applyInstructionSchemas(schemas, outCount) {
            outCount = clampCount(outCount || (schemas && schemas.length) || 1, AI_ACTION_MAX_OUTPUTS)
            while (outputSchemasState.length < outCount) {
                outputSchemasState.push([])
            }
            if (outputSchemasState.length > outCount) {
                outputSchemasState = outputSchemasState.slice(0, outCount)
            }
            if (Array.isArray(schemas)) {
                for (var i = 0; i < outCount; i++) {
                    var block = schemas[i] || schemas[0] || []
                    outputSchemasState[i] = normalizeSchemaBlock(block || [])
                }
            }
            if (activeOutTab >= outCount) {
                activeOutTab = outCount - 1
            }
            applySuggestedOutputsCount(outCount)
        }

        function softPersistPortCounts(inCount, outCount) {
            // Guarda conteos sin cerrar el diálogo (para que Aceptar/reabrir no los pierda)
            var instruction = ($('#ai-action-instruction-'+ID).val() || '').trim()
            var schemas = outputSchemasState.slice(0, outCount).map(function(block) {
                return normalizeSchemaBlock(block || [])
            })
            var sqls = sqlsState.slice(0, outCount).map(function(s) {
                return (s || '').trim()
            })
            var paramsAI = {
                id: ID,
                parameters: [{
                    inputs_count: inCount,
                    outputs_count: outCount,
                    instruction: instruction,
                    output_schema: schemas,
                    output_schemas: schemas,
                    sql: sqls[0] || '',
                    sqls: sqls
                }],
                'schema-old': schemaEdge,
                schema: outCount <= 1
                    ? ((schemas[0] || []).map(function(col) { return col.name }))
                    : schemas.map(function(block) {
                        return (block || []).map(function(col) { return col.name })
                    })
            }
            isAlreadyInCanvas(jsonParams, paramsAI, ID)
        }

        function applyInstructionPorts(resp) {
            var inCount = clampCount(
                (resp && resp.inputs_count) || $('#inputs-count-'+ID).val(),
                AI_ACTION_MAX_INPUTS
            )
            var outCount = clampCount(
                (resp && resp.outputs_count) || $('#outputs-count-'+ID).val(),
                AI_ACTION_MAX_OUTPUTS
            )
            $('#inputs-count-'+ID).val(inCount)
            if (resp && resp.schemas_suggested) {
                applyInstructionSchemas(
                    resp.output_schemas || (resp.output_schema ? [resp.output_schema] : []),
                    outCount
                )
            } else {
                applySuggestedOutputsCount(outCount)
            }
            // Los puertos del canvas se crean ya al sugerir (no hace falta Aceptar solo para verlos)
            context.syncPorts(inCount, outCount)
            softPersistPortCounts(inCount, outCount)
            if (ETL_NODE_STYLE && ETL_NODE_STYLE.ai) {
                icon.setColor(ETL_NODE_STYLE.ai.gear)
            }
            return {inputs: inCount, outputs: outCount}
        }

        $('#ai-action-suggest-from-instr-'+ID).on('click', function() {
            var instruction = ($('#ai-action-instruction-'+ID).val() || '').trim()
            if (!instruction) {
                alert(gettext('Indicate the natural-language instruction.'))
                return
            }
            var inCount = clampCount($('#inputs-count-'+ID).val(), AI_ACTION_MAX_INPUTS)
            var outCount = clampCount($('#outputs-count-'+ID).val(), AI_ACTION_MAX_OUTPUTS)
            var localIn = parseInputsFromInstruction(instruction)
            var localOut = parseOutputsFromInstruction(instruction)
            // Aplicar ya la heurística local (p. ej. join → 2/1) aunque falle el backend
            if (localIn || localOut) {
                applyInstructionPorts({
                    inputs_count: localIn || inCount,
                    outputs_count: localOut || outCount,
                    schemas_suggested: false
                })
            }
            var status = $('#ai-action-generate-status-'+ID)
            status.text(gettext('Suggesting…'))
            $('#ai-action-suggest-from-instr-'+ID).prop('disabled', true)
            var inputSchemas = schemasForGenerate(localIn || inCount)
            var canSuggestSchemas = inputSchemasHaveColumns(inputSchemas)
            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_ai_action_suggest_from_instruction/',
                contentType: 'application/json',
                data: JSON.stringify({
                    instruction: instruction,
                    inputs_count: localIn || inCount,
                    outputs_count: localOut || outCount,
                    suggest_outputs: true,
                    suggest_schemas: canSuggestSchemas,
                    input_schemas: canSuggestSchemas ? inputSchemas : []
                }),
                beforeSend: function(xhr) {
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'))
                },
                success: function(resp) {
                    applyInstructionPorts(resp || {})
                    status.text('')
                },
                error: function(xhr) {
                    // Si la heurística local ya puso puertos, no molestar con alert
                    if (!(localIn || localOut)) {
                        var err = (xhr.responseJSON && xhr.responseJSON.error) || gettext('Could not suggest from the instruction.')
                        alert(err)
                    }
                    status.text('')
                },
                complete: function() {
                    $('#ai-action-suggest-from-instr-'+ID).prop('disabled', false)
                }
            })
        })

        $('#ai-action-add-col-'+ID).on('click', function() {
            addOutputColRow('', 'text')
        })
        $(document).on('click', '#ai-action-out-cols-'+ID+' .ai-action-col-remove', function() {
            $(this).closest('.ai-action-col-row').remove()
            if (!$('#ai-action-out-cols-'+ID+' .ai-action-col-row').length) {
                addOutputColRow('', 'text')
            }
        })

        $('#ai-action-copy-schema-'+ID).on('click', function() {
            try {
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)
            } catch (e) {
                schemaEdge = []
            }
            outputSchemasState[activeOutTab] = incomingColumnList()
            renderActiveTabCols()
        })

        icon.on('click', function() {
            setTimeout(function() {
                renderAIActionChips()
                try {
                    schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)
                } catch (e) {
                    schemaEdge = []
                }
                var inCount = clampCount(getStoredParamValue(ID, 'inputs_count') || '1', AI_ACTION_MAX_INPUTS)
                var outCount = clampCount(getStoredParamValue(ID, 'outputs_count') || '1', AI_ACTION_MAX_OUTPUTS)
                $('#inputs-count-'+ID).val(inCount)
                $('#outputs-count-'+ID).val(outCount)
                loadStoredSchemas(outCount)
                $('#ai-action-instruction-'+ID).val(getStoredParamValue(ID, 'instruction') || '')
                $('#ai-action-suggest-status-'+ID).text('')
                $('#ai-action-generate-status-'+ID).text('')
                ensureAIActionSqlEditor()
                renderActiveTabSql()
            }, 100)
            $('#dialog-ai-action-'+ID).modal('show')
            setTimeout(function() {
                ensureAIActionSqlEditor()
                renderActiveTabSql()
            }, 250)
        })

        $('#ai-action-suggest-schema-'+ID).on('click', function() {
            var inCount = clampCount($('#inputs-count-'+ID).val(), AI_ACTION_MAX_INPUTS)
            var outCount = clampCount($('#outputs-count-'+ID).val(), AI_ACTION_MAX_OUTPUTS)
            $('#inputs-count-'+ID).val(inCount)
            $('#outputs-count-'+ID).val(outCount)
            persistActiveTabSql()
            var jobs = []
            for (var ti = 0; ti < outCount; ti++) {
                var sqlText = (sqlsState[ti] || '').trim()
                if (sqlText) {
                    jobs.push({index: ti, sql: sqlText})
                }
            }
            if (!jobs.length) {
                alert(gettext('Paste or generate the SQL first.'))
                return
            }
            var status = $('#ai-action-suggest-status-'+ID)
            status.text(gettext('Suggesting…'))
            $('#ai-action-suggest-schema-'+ID).prop('disabled', true)
            var inputSchemas = schemasForGenerate(inCount)
            var errors = []
            var suggested = 0
            function finishSuggest() {
                $('#ai-action-suggest-schema-'+ID).prop('disabled', false)
                renderActiveTabCols()
                if (errors.length && !suggested) {
                    status.text('')
                    alert(errors[0])
                    return
                }
                status.text('')
                if (errors.length) {
                    alert(errors.join('\n'))
                }
            }
            // En serie: evita carreras en tablas temporales del dry-run
            function runJob(pos) {
                if (pos >= jobs.length) {
                    finishSuggest()
                    return
                }
                var job = jobs[pos]
                $.ajax({
                    type: 'POST',
                    url: '/gvsigonline/etl/etl_ai_action_suggest_schema/',
                    contentType: 'application/json',
                    data: JSON.stringify({
                        sql: job.sql,
                        input_schemas: inputSchemas
                    }),
                    beforeSend: function(xhr) {
                        xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'))
                    },
                    success: function(resp) {
                        outputSchemasState[job.index] = normalizeSchemaBlock(resp.output_schema || [])
                        suggested += 1
                    },
                    error: function(xhr) {
                        var err = (xhr.responseJSON && xhr.responseJSON.error) || gettext('Could not suggest the output schema.')
                        errors.push(gettext('Output') + ' ' + (job.index + 1) + ': ' + err)
                    },
                    complete: function() {
                        runJob(pos + 1)
                    }
                })
            }
            runJob(0)
        })

        $('#ai-action-generate-'+ID).on('click', function() {
            var instruction = ($('#ai-action-instruction-'+ID).val() || '').trim()
            if (!instruction) {
                alert(gettext('Indicate the natural-language instruction.'))
                return
            }
            var localIn = parseInputsFromInstruction(instruction)
            var localOut = parseOutputsFromInstruction(instruction)
            var count = clampCount(localIn || $('#inputs-count-'+ID).val(), AI_ACTION_MAX_INPUTS)
            var declaredOut = clampCount($('#outputs-count-'+ID).val(), AI_ACTION_MAX_OUTPUTS)
            var outCount = localOut || inferOutputsFromInstruction(instruction, declaredOut)
            // Ajustar puertos ya (join → 2/1) aunque aún no haya esquemas
            applyInstructionPorts({
                inputs_count: count,
                outputs_count: outCount,
                schemas_suggested: false
            })
            var status = $('#ai-action-generate-status-'+ID)
            status.text(gettext('Generating…'))
            $('#ai-action-generate-'+ID).prop('disabled', true)
            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_ai_action_generate/',
                contentType: 'application/json',
                data: JSON.stringify({
                    instruction: instruction,
                    inputs_count: count,
                    outputs_count: outCount,
                    output_schema: outputSchemasState[0] || [],
                    output_schemas: outputSchemasState.slice(0, outCount),
                    input_schemas: schemasForGenerate(count)
                }),
                beforeSend: function(xhr) {
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'))
                },
                success: function(resp) {
                    var respSqls = Array.isArray(resp.sqls) && resp.sqls.length
                        ? resp.sqls
                        : [resp.sql || '']
                    count = clampCount(resp.inputs_count || count, AI_ACTION_MAX_INPUTS)
                    outCount = clampCount(
                        Math.max(outCount, resp.outputs_count || 1, respSqls.length),
                        AI_ACTION_MAX_OUTPUTS
                    )
                    $('#inputs-count-'+ID).val(count)
                    $('#outputs-count-'+ID).val(outCount)
                    context.syncPorts(count, outCount)
                    while (outputSchemasState.length < outCount) {
                        outputSchemasState.push([])
                    }
                    sqlsState = []
                    for (var i = 0; i < outCount; i++) {
                        sqlsState.push(typeof respSqls[i] === 'string' ? respSqls[i] : '')
                    }
                    var respSchemas = null
                    if (Array.isArray(resp.output_schemas) && resp.output_schemas.length) {
                        respSchemas = resp.output_schemas
                    } else if (resp.output_schema && resp.output_schema.length) {
                        respSchemas = [resp.output_schema]
                    }
                    var anySchema = false
                    if (respSchemas) {
                        for (var s = 0; s < outCount; s++) {
                            var block = normalizeSchemaBlock(respSchemas[s] || respSchemas[0] || [])
                            if (block && block.length) {
                                outputSchemasState[s] = block
                                anySchema = true
                            }
                        }
                    }
                    activeOutTab = 0
                    renderOutTabs(outCount, true)
                    ensureAIActionSqlEditor()
                    renderActiveTabSql()
                    softPersistPortCounts(count, outCount)
                    if (anySchema) {
                        status.text(gettext('SQL and output schemas generated. Review the tabs; use Suggest from SQL if you edit the query.'))
                    } else {
                        status.text(gettext('SQL generated. Connect inputs to fill schemas (Suggest from SQL).'))
                    }
                },
                error: function(xhr) {
                    var err = (xhr.responseJSON && xhr.responseJSON.error) || gettext('Could not generate the SQL.')
                    status.text('')
                    alert(err)
                },
                complete: function() {
                    $('#ai-action-generate-'+ID).prop('disabled', false)
                }
            })
        })

        $('#ai-action-accept-'+ID).on('click', function() {
            var inCount = clampCount($('#inputs-count-'+ID).val(), AI_ACTION_MAX_INPUTS)
            var outCount = clampCount($('#outputs-count-'+ID).val(), AI_ACTION_MAX_OUTPUTS)
            $('#inputs-count-'+ID).val(inCount)
            $('#outputs-count-'+ID).val(outCount)
            persistActiveTabCols()
            renderOutTabs(outCount)
            persistActiveTabCols()
            var instruction = ($('#ai-action-instruction-'+ID).val() || '').trim()
            var schemas = outputSchemasState.slice(0, outCount).map(function(block) {
                return normalizeSchemaBlock(block)
            })
            var sqls = sqlsState.slice(0, outCount).map(function(s) {
                return (s || '').trim()
            })
            var sqlText = sqls[0] || ''

            var paramsAI = {"id": ID,
            "parameters": [
                {"inputs_count": inCount,
                "outputs_count": outCount,
                "instruction": instruction,
                "output_schema": schemas,
                "output_schemas": schemas,
                "sql": sqlText,
                "sqls": sqls}
            ]}
            var schemaMod = schemas.map(function(block) {
                if (block && block.length) {
                    return block.map(function(col) { return col.name })
                }
                return incomingColumnList().map(function(col) { return col.name })
            })
            if (outCount <= 1) {
                schemaMod = schemaMod[0] || []
            }
            paramsAI['schema-old'] = schemaEdge
            paramsAI['schema'] = schemaMod
            context.syncPorts(inCount, outCount)
            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsAI, ID)
            if (typeof propagateSchemaFrom === 'function' && context.canvas) {
                propagateSchemaFrom(ID, context.canvas, { skipStart: true })
            }
            icon.setColor(ETL_NODE_STYLE.ai.gear)
            $('#dialog-ai-action-'+ID).modal('hide')
        })
    },

    /**
     * Ajusta entradas (≤5) y salidas (≤10). Por defecto una de cada;
     * al aceptar se crean o quitan puertos (y cables de los que sobran).
     */
    syncPorts: function(inCount, outCount)
    {
        inCount = Math.max(1, Math.min(5, parseInt(inCount, 10) || 1))
        outCount = Math.max(1, Math.min(10, parseInt(outCount, 10) || 1))
        // getChildren() ya devuelve las figuras (no {figure, locator})
        var children = this.getChildren()
        var inputLabels = []
        var outputLabels = []
        var i
        for (i = 1; i < children.getSize(); i++) {
            var fig = children.get(i)
            if (!fig) {
                continue
            }
            if (typeof fig.getOutputPort === 'function' && fig.getOutputPort(0)) {
                outputLabels.push(fig)
            } else if (typeof fig.getInputPort === 'function' && fig.getInputPort(0)) {
                inputLabels.push(fig)
            }
        }

        var canvas = this.getCanvas()
        function detach(port) {
            if (!(canvas && port)) {
                return
            }
            var conns = port.getConnections().clone()
            for (var c = 0; c < conns.getSize(); c++) {
                canvas.remove(conns.get(c))
            }
        }

        while (inputLabels.length > inCount) {
            var dropIn = inputLabels.pop()
            detach(dropIn.getInputPort(0))
            this.remove(dropIn)
        }
        while (inputLabels.length < inCount) {
            var idxIn = inputLabels.length
            var labelIn = new draw2d.shape.basic.Label({
                text: gettext('Input') + ' ' + (idxIn + 1),
                stroke: 0.2, radius: 0, bgColor: '#ffffff',
                padding: {left: 10, top: 3, right: 10, bottom: 5},
                fontColor: '#111111', resizeable: true
            })
            var portDirIn = 'in' + 'put'
            var input = labelIn.createPort(portDirIn)
            input.setName('input_' + labelIn.id)
            // Antes de la primera salida
            var insertAt = 1 + inputLabels.length
            this.add(labelIn, null, insertAt)
            inputLabels.push(labelIn)
        }
        for (i = 0; i < inputLabels.length; i++) {
            inputLabels[i].setText(gettext('Input') + ' ' + (i + 1))
        }

        while (outputLabels.length > outCount) {
            var dropOut = outputLabels.pop()
            detach(dropOut.getOutputPort(0))
            this.remove(dropOut)
        }
        while (outputLabels.length < outCount) {
            var idxOut = outputLabels.length
            var labelOut = new draw2d.shape.basic.Label({
                text: gettext('Output') + (outCount > 1 || idxOut > 0 ? (' ' + (idxOut + 1)) : ''),
                stroke: 0.2, radius: 0, bgColor: '#ffffff',
                padding: {left: 40, top: 3, right: 10, bottom: 5},
                fontColor: '#111111', resizeable: true
            })
            var portDirOut = 'out' + 'put'
            var output = labelOut.createPort(portDirOut)
            output.setName('output_' + labelOut.id)
            this.add(labelOut)
            outputLabels.push(labelOut)
        }
        for (i = 0; i < outputLabels.length; i++) {
            outputLabels[i].setText(
                gettext('Output') + (outputLabels.length > 1 ? (' ' + (i + 1)) : '')
            )
        }

        var inputNames = inputLabels.map(function(lab) { return lab.getInputPort(0).getName() })
        var outputNames = outputLabels.map(function(lab) { return lab.getOutputPort(0).getName() })
        var found = false
        for (i = 0; i < listLabel.length; i++) {
            if (listLabel[i][0] === this.id) {
                listLabel[i] = [this.id, inputNames, outputNames]
                found = true
                break
            }
        }
        if (!found) {
            listLabel.push([this.id, inputNames, outputNames])
        }
        // draw2d cachea getPorts(): si no se limpia, al ejecutar solo aparecen
        // los puertos previos a syncPorts (p. ej. 1 entrada aunque haya 2).
        this.cachedPorts = null
    },

    // compat: por si quedó alguna llamada antigua
    syncInputPorts: function(count) {
        this.syncPorts(count, 1)
    },

    addEntity: function(optionalIndex)
    {
        var labelIn = new draw2d.shape.basic.Label({
            text: gettext('Input') + ' 1',
            stroke: 0.2, radius: 0, bgColor: '#ffffff',
            padding: {left: 10, top: 3, right: 10, bottom: 5},
            fontColor: '#111111', resizeable: true
        })
        var labelOut = new draw2d.shape.basic.Label({
            text: gettext('Output'),
            stroke: 0.2, radius: 0, bgColor: '#ffffff',
            padding: {left: 40, top: 3, right: 10, bottom: 5},
            fontColor: '#111111', resizeable: true
        })

        var input = labelIn.createPort('input')
        input.setName('input_' + labelIn.id)
        var output = labelOut.createPort('output')
        output.setName('output_' + labelOut.id)

        if ($.isNumeric(optionalIndex)) {
            this.add(labelIn, null, optionalIndex + 1)
            this.add(labelOut, null, optionalIndex + 1)
        } else {
            this.add(labelIn)
            this.add(labelOut)
        }
        listLabel.push([this.id, [input.name], [output.name]])
        return labelIn
    },

    removeEntity: function(index)
    {
        this.remove(this.children.get(index + 1).figure)
    },

    getEntity: function(index)
    {
        return this.children.get(index + 1).figure
    },

    setName: function(name)
    {
        this.classLabel.setText(name)
        return this
    },

    getPersistentAttributes: getPerAttr,

    setPersistentAttributes: function(memento)
    {
        this._super(memento)
        this.setName(memento.name)
        // No rehidratar entity a entity (addEntity crea in+out a la vez).
        // Contar desde parámetros o desde el memento y syncPorts.
        var inCount = 1
        var outCount = 1
        try {
            if (typeof jsonParams !== 'undefined' && Array.isArray(jsonParams)) {
                for (var j = 0; j < jsonParams.length; j++) {
                    if (jsonParams[j] && jsonParams[j].id === this.id && jsonParams[j].parameters && jsonParams[j].parameters[0]) {
                        var p0 = jsonParams[j].parameters[0]
                        inCount = parseInt(p0.inputs_count, 10) || 1
                        outCount = parseInt(p0.outputs_count, 10) || 1
                        break
                    }
                }
            }
            if ((inCount === 1 && outCount === 1) && memento && Array.isArray(memento.entities)) {
                var nIn = 0
                var nOut = 0
                for (var e = 0; e < memento.entities.length; e++) {
                    var txt = (memento.entities[e].text || '').toLowerCase()
                    if (txt.indexOf('input') !== -1 || txt.indexOf('entrada') !== -1) {
                        nIn++
                    } else {
                        nOut++
                    }
                }
                if (nIn) {
                    inCount = nIn
                }
                if (nOut) {
                    outCount = nOut
                }
            }
        } catch (err) {}
        this.syncPorts(inCount, outCount)
        return this
    }
});

//// PAD ATTRIBUTE////

// Lado de relleno de «Rellena atributo»: el valor es «Right» o «Left». Los flujos guardados antes
// llevaban el texto del desplegable en el idioma del usuario.
var ETL_PAD_RIGHT_WORDS = ['right', 'derecha', 'dreta', 'direita', 'droite', 'rechts', 'eskuina', 'eskuinaldea'];
function etlPadSideIsRight(value) {
    return ETL_PAD_RIGHT_WORDS.indexOf(String(value || '').trim().toLowerCase()) >= 0;
}

trans_PadAttr = draw2d.shape.layout.VerticalLayout.extend({

    NAME: "trans_PadAttr",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Pad Attribute"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-pad-attr-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext("Pad Attribute"))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Attribute to pad:')+'</label>'+
                                '<select class="form-control" id="attr-'+ID+'"> </select>'+
                            '</div>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Length desired:')+'</label>'+
                                '<input id="length-'+ID+'" type="number" value="0" class="form-control" >'+
                            '</div>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Side to pad:')+'</label>'+
                                '<select class="form-control" id="side-option-'+ID+'">' +
                                    '<option value="Right">'+gettext('Right')+'</option>'+
                                    '<option value="Left">'+gettext('Left')+'</option>'+
                                '</select>'+
                            '</div>'+
                            '<div>'+
                            '<label class="col-form-label">'+gettext('Pad String:')+'</label>'+
                                '<input id="string-'+ID+'" type="text" value="" class="form-control" pattern="[A-Za-z]{3}" >'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="pad-attr-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

        icon.on("click", function(){

            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                }

                // Los flujos antiguos guardaban el texto traducido («Derecha», «Izquierda»…)
                var side = getStoredParamValue(ID, 'side-option')
                if (side && side !== 'Right' && side !== 'Left') {
                    $('#side-option-'+ID).val(etlPadSideIsRight(side) ? 'Right' : 'Left')
                }

            },100);

            $('#dialog-pad-attr-'+ID).modal('show')

        });

        $('#pad-attr-accept-'+ID).click(function() {

            var paramsPad = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val(),
                "length": $('#length-'+ID).val(),
                "side-option": $('#side-option-'+ID).val(),
                "string": $('#string-'+ID).val()}
            ]}

            schemaMod =[...schemaEdge]
            schemaMod.splice(schemaMod.indexOf($('#attr-'+ID).val()), 1)
            schemaMod.push($('#attr-'+ID).val())

            paramsPad['schema-old'] = schemaEdge
            paramsPad['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsPad, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-pad-attr-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
	     }

         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// FILTER DUPLICATES ////

trans_FilterDupli = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_FilterDupli",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Filter Duplicate"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

      var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        //adding dialog for choosing parameters of the transformer
        $('#canvas-parent').append('<div id="dialog-filter-dupli-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Filter Duplicate'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<label form="attr" class="col-form-label">'+gettext('Attributes that must be uniques:')+'</label>'+
                            '<select class="form-control" size="8" multiple  id="attr-'+ID+'"> </select>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="filter-dupli-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        icon.on("click", function(){

            setTimeout(function(){
                
                try{
                    // if it's not the first time opening parameters dialog
                    //json figure task will has already the schemas
                    //old is the schema that came from the edge
                    //the other one is result schema depending of parameters chosen
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                //get schema from the edge
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                //if edge schema and old schema is not the same is the first time you open parameters or
                //something was changed in the edge so we hace to create a new schema option
                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                }

            },100);
            
            $('#dialog-filter-dupli-'+ID).modal('show')

        });

        $('#filter-dupli-accept-'+ID).click(function() {

            //parameters selected to json
            var paramsRemove = {"id": ID,
            "parameters": [
            {"attr": $('#attr-'+ID).val()}
            ]}
            
            //updating schema-old and schema parameters in json
            paramsRemove['schema-old'] = schemaEdge
            paramsRemove['schema'] = schemaEdge

            //add the schema to a later edge if it exists
            passSchemaToEdgeConnected(ID, listLabel, schemaEdge, context.canvas)
            
            //check if parameters are already in json canvas
            isAlreadyInCanvas(jsonParams, paramsRemove, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            //set red color to another in order to know if parameters are checked
            icon.setColor('#4682B4')
            
            $('#dialog-filter-dupli-'+ID).modal('hide')

        });

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Unique"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label3 =new draw2d.shape.basic.Label({
            text: gettext("Duplicated"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     var output2= label3.createPort("output");
         output.setName("output_"+label3.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
             this.add(label3, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
             this.add(label3);
         }
         
         listLabel.push([this.id, [input.name], [output.name, output2.name]])

	     return label1, label2, label3;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// VALIDATE GEOMETRIES ////

trans_ValGeom = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_ValGeom",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Validate Geometry"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

      var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        //adding dialog for choosing parameters of the transformer
        $('#canvas-parent').append('<div id="dialog-val-geom-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Validate Geometry'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                        '<div>'+
                            '<input type="checkbox" id="stop-'+ID+'" value="false" />'+
                            '<label for="checkbox">'+gettext('Stop workspace if there are invalid geometries')+'</label>'+											
                        '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="val-geom-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        $("#stop-"+ID).change(function() {
            if ($('#stop-'+ID).is(':checked')) {
                $('#stop-'+ID).val('true')
            }else{
                $('#stop-'+ID).val('false')
            }
        });

        icon.on("click", function(){

            setTimeout(function(){
                
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                }

            },100);
            
            $('#dialog-val-geom-'+ID).modal('show')

        });

        if ($('#stop-'+ID).is(':checked')) {
            $('#stop-'+ID).val('true')
        }else{
            $('#stop-'+ID).val('false')
        }

        console.log($('#stop-'+ID).val())

        $('#val-geom-accept-'+ID).click(function() {

            //parameters selected to json
            var paramsValGeom = {"id": ID,
            "parameters": [
            {"stop": $('#stop-'+ID).val()}
            ]}
            
            paramsValGeom['schema-old'] = schemaEdge

            schemaModA = [...schemaEdge]
            schemaModB = [...schemaEdge]
            
            schemaMod = [schemaModA.concat(['_valid']), schemaModB.concat(['_valid', '_reason', '_location'])]
            
            paramsValGeom['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            
            isAlreadyInCanvas(jsonParams, paramsValGeom, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-val-geom-'+ID).modal('hide')

        });

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Valid"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label3 =new draw2d.shape.basic.Label({
            text: gettext("Invalid"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     var output2= label3.createPort("output");
         output2.setName("output_"+label3.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
             this.add(label3, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
             this.add(label3);
         }
         
         listLabel.push([this.id, [input.name], [output.name, output2.name]])

	     return label1, label2, label3;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// SIMPLE GEOMETRIES ////

trans_SimpGeom = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_SimpGeom",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Simple Geometry"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

      var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        //adding dialog for choosing parameters of the transformer
        $('#canvas-parent').append('<div id="dialog-simp-geom-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Simple Geometry'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                        '<div>'+
                            '<input type="checkbox" id="stop-'+ID+'" value="false" />'+
                            '<label for="checkbox">'+gettext('Stop workspace if some geometry is not simple')+'</label>'+											
                        '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="simp-geom-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        $("#stop-"+ID).change(function() {
            if ($('#stop-'+ID).is(':checked')) {
                $('#stop-'+ID).val('true')
            }else{
                $('#stop-'+ID).val('false')
            }
        });

        icon.on("click", function(){

            setTimeout(function(){
                
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                }

            },100);
            
            $('#dialog-simp-geom-'+ID).modal('show')

        });

        if ($('#stop-'+ID).is(':checked')) {
            $('#stop-'+ID).val('true')
        }else{
            $('#stop-'+ID).val('false')
        }


        $('#simp-geom-accept-'+ID).click(function() {

            //parameters selected to json
            var paramsValGeom = {"id": ID,
            "parameters": [
            {"stop": $('#stop-'+ID).val()}
            ]}
            
            paramsValGeom['schema-old'] = schemaEdge

            schemaMod = [schemaEdge, schemaEdge]
            
            paramsValGeom['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            
            isAlreadyInCanvas(jsonParams, paramsValGeom, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-simp-geom-'+ID).modal('hide')

        });

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Simple"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label3 =new draw2d.shape.basic.Label({
            text: gettext("Not simple"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     var output2= label3.createPort("output");
         output2.setName("output_"+label3.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
             this.add(label3, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
             this.add(label3);
         }
         
         listLabel.push([this.id, [input.name], [output.name, output2.name]])

	     return label1, label2, label3;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// MODIFY VALUE ATTRIBUTE ////

trans_ModifyValue = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_ModifyValue",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Modify Value"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-modify-value-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Modify Value'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Attribute to modify:')+'</label>'+
                                    '<select class="form-control" id="attr-'+ID+'"> </select>'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('New value:')+'</label>'+
                                    '<input id="value-'+ID+'" type="text" size="40" value="" class="form-control" pattern="[A-Za-z]{3}" placeholder="'+gettext('New attribute value')+'">'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="modify-value-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                }

            },100);

            $('#dialog-modify-value-'+ID).modal('show')

        });

        $('#modify-value-accept-'+ID).click(function() {

            var paramsModifyValue = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val(),
                "value": $('#value-'+ID).val() }
            ]}

            paramsModifyValue['schema-old'] = schemaEdge
            paramsModifyValue['schema'] = schema

            passSchemaToEdgeConnected(ID, listLabel, schema, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsModifyValue, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-modify-value-'+ID).modal('hide')

        });

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// COUNTER ////

trans_Counter = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Counter",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Counter"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-counter-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Counter'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('New counter attribute:')+'</label>'+
                                    '<input id="attr-'+ID+'" type="text" size="40" value="_count" class="form-control" pattern="[A-Za-z]{3}">'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Group by:')+'</label>'+
                                    '<select class="form-control" id="group-by-attr-'+ID+'"> </select>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="counter-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                schemaEdge = ['-'].concat(schemaEdge)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#group-by-attr-'+ID), schema, getStoredParamValue(ID, 'group-by-attr'))
                }

            },100);

            $('#dialog-counter-'+ID).modal('show')

        });

        $('#counter-accept-'+ID).click(function() {

            var paramsCounter = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val(),
                "group-by-attr": $('#group-by-attr-'+ID).val()}
            ]}

            schemaMod =[...schemaEdge]
            
            schemaMod.push($('#attr-'+ID).val())

            schemaMod.shift();
            
            paramsCounter['schema'] = schemaMod
            paramsCounter['schema-old'] = schemaEdge

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsCounter, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-counter-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});


//// STATTISTICS ////

trans_Stats = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Stats",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Statistics"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

      var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        //adding dialog for choosing parameters of the transformer
        $('#canvas-parent').append('<div id="dialog-stats-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Statistics'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Group by:')+gettext('Optional')+'</label>'+
                                '<select class="form-control" id="group-by-attr-'+ID+'"> </select>'+
                            '</div>'+
                            '<div>'+
                                '<label form="attr" class="col-form-label">'+gettext('Numeric attribute')+':</label>'+
                                '<select class="form-control" id="attr-'+ID+'"> </select>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="stats-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        
        icon.on("click", function(){

            setTimeout(function(){
                
                try{
                    // if it's not the first time opening parameters dialog
                    //json figure task will has already the schemas
                    //old is the schema that came from the edge
                    //the other one is result schema depending of parameters chosen
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                //get schema from the edge
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                schemaEdge = ['-'].concat(schemaEdge)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    var statsAttrs = schema.filter(function(c){ return c != '-'; });
                    refillSelectPreserving($('#attr-'+ID), statsAttrs, getStoredParamValue(ID, 'attr'))
                    refillSelectPreserving($('#group-by-attr-'+ID), schema, getStoredParamValue(ID, 'group-by-attr'))
                }

            },100);

            $('#dialog-stats-'+ID).modal('show')

        });

        $('#stats-accept-'+ID).click(function() {

            //parameters selected to json
            var paramsStats = {"id": ID,
            "parameters": [
            {"attr": $('#attr-'+ID).val(),
            "group-by-attr":  $('#group-by-attr-'+ID).val()
            }
            ]}

            schemaMod =['_max', '_min', '_count', '_sum', '_mean', '_median', '_mode', '_desv']
            
            if ($('#group-by-attr-'+ID).val() != '-'){
                schemaMod = [$('#group-by-attr-'+ID).val()].concat(schemaMod)
            }

            //updating schema-old and schema parameters in json
            paramsStats['schema-old'] = schemaEdge
            paramsStats['schema'] = schemaMod

            //add the schema to a later edge if it exists
            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            
            //check if parameters are already in json canvas
            isAlreadyInCanvas(jsonParams, paramsStats, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            //set red color to another in order to know if parameters are checked
            icon.setColor('#4682B4')
            
            $('#dialog-stats-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// CALCULATOR ////

trans_Calculator = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Calculator",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Calculator"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-calculator-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog modal-lg" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Calculator'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body" style="max-height:none;overflow-y:visible">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Attribute:')+'</label>'+
                                '<select class="form-control" id="attr-'+ID+'"> </select>'+
                            '</div>'+
                            '<div style="display:flex;gap:10px;margin-top:10px">'+
                                '<div style="flex:1;min-width:0">'+
                                    '<label class="col-form-label">'+gettext('Attributes:')+'</label>'+
                                    '<div id="schema-calculator" style="height:120px;overflow-y:auto;border:1px solid #ddd;border-radius:4px">'+
                                        '<ul id="schema-calculator-'+ID+'" class="nav flex-column" style="margin:0">'+
                                        '</ul>'+
                                    '</div>'+
                                '</div>'+
                                '<div style="flex:1;min-width:0">'+
                                    '<label class="col-form-label"><a href="https://www.postgresql.org/docs/9.1/functions-math.html" target="_blank">'+gettext('Math functions:')+'</a></label>'+
                                    '<div id="functions-calculator" style="height:120px;overflow-y:auto;border:1px solid #ddd;border-radius:4px">'+
                                        '<ul id="functions-'+ID+'" class="nav flex-column" style="margin:0">'+
                                            '<li class="nav-item"><a class="nav-link active" name="+">&#43;</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="-">&#8722;</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="*">&#215;</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="/">&#247;</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="|/">&#8730;x</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="^2">x&#178;</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="sin()">sin(x)</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="cos()">cos(x)</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="tan()">tan(x)</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="pi()">&#960;</a></li>'+
                                        '</ul>'+
                                    '</div>'+
                                '</div>'+
                                '<div style="flex:1;min-width:0">'+
                                    '<label class="col-form-label"><a href="https://www.postgresql.org/docs/9.1/functions-string.html" target="_blank">'+gettext('String functions:')+'</a></label>'+
                                    '<div id="functions-string" style="height:120px;overflow-y:auto;border:1px solid #ddd;border-radius:4px">'+
                                        '<ul id="functions-string-'+ID+'" class="nav flex-column" style="margin:0">'+
                                            '<li class="nav-item"><a class="nav-link active" name="||">'+gettext('Concatenate string')+'</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="lower()">'+gettext('Lower case')+'</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="upper()">'+gettext('Upper case')+'</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="substring('+"'string'"+' from 2 for 3)">'+gettext('Substring')+'</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="trim(both '+ "'s'  from 'string')"+'">'+gettext('Trim string')+'</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="length()">'+gettext('Length string')+'</a></li>'+
                                            '<li class="nav-item"><a class="nav-link active" name="replace('+"'string', 'from', 'to'"+')">'+gettext('Replace')+'</a></li>'+
                                        '</ul>'+
                                    '</div>'+
                                '</div>'+
                            '</div>'+
                            ''+
                            '<div style="margin-top:120px">'+
                                '<label class="col-form-label">'+gettext('Expression:')+'</label>'+
                                '<textarea id="expression-'+ID+'" rows="5" class="form-control" style="min-height:100px;font-family:\'Courier New\',Courier,monospace;font-size:13px;background:#1e1e2e;color:#cdd6f4;border:1px solid #45475a;border-radius:4px;resize:vertical" placeholder="'+gettext('For more math functions check above link.')+'"></textarea>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="calculator-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                    
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge

                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                    $('#schema-calculator-'+ID).empty()
                    for (i = 0; i < schema.length; i++){
                        $('#schema-calculator-'+ID).append('<li class="nav-item"><a class="nav-link active">'+schema[i]+'</a></li>')
                    }
                //this else only for this transformer for selecting attributes
                }else{
                    schema = schemaEdge
                    $('#schema-calculator-'+ID).empty()
                    for (i = 0; i < schema.length; i++){
                        $('#schema-calculator-'+ID).append('<li class="nav-item"><a class="nav-link active">'+schema[i]+'</a></li>')
                    }
                }

            },100);
             
            
            $('#dialog-calculator-'+ID).modal('show')
        });

        $(document).off("dblclick", "#schema-calculator-"+ID+" > li > a")

        $(document).on("dblclick", "#schema-calculator-"+ID+" > li > a", function(){
            var text = '"'+this.text+'"'
            var textarea = document.getElementById('expression-'+ID)
            
            if (textarea.value.charAt(textarea.value.length-1) == ')'){

                textarea.value = textarea.value.substring(0,textarea.value.length-1) + text + ')'

            }else{

                textarea.value = textarea.value + text

            }
         });
         
        $(document).off("dblclick", "#functions-"+ID+" > li > a")
        $(document).off("dblclick", "#functions-string-"+ID+" > li > a")

        function insertCalcFunction(textarea, text) {
            textarea.value = textarea.value + text;
            var end = textarea.selectionEnd;
            if (textarea.value.charAt(textarea.value.length - 1) == ')') {
                textarea.focus();
                textarea.selectionEnd = end - 1;
            }
        }

        $(document).on("dblclick", "#functions-"+ID+" > li > a", function(){
            var textarea = document.getElementById('expression-'+ID)
            insertCalcFunction(textarea, this.name);
        });

        $(document).on("dblclick", "#functions-string-"+ID+" > li > a", function(){
            var textarea = document.getElementById('expression-'+ID)
            insertCalcFunction(textarea, this.name);
        });

        $('#calculator-accept-'+ID).click(function() {

            var paramsCalculator = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val(),
                "expression": $('#expression-'+ID).val()}
            ]}
           
            paramsCalculator['schema'] = schema
            paramsCalculator['schema-old'] = schemaEdge

            passSchemaToEdgeConnected(ID, listLabel, schema, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsCalculator, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-calculator-'+ID).modal('hide')

        })
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 
                 entity.id = e.id;
                 
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// CHANGE ATTRIBUTE TYPE ////

trans_ChangeAttrType = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_ChangeAttrType",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Change Attr. Type"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-change-attr-type-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext("Change Attribute Type"))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Attribute to change type:')+'</label>'+
                                    '<select class="form-control" id="attr-'+ID+'"> </select>'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('To data type:')+'</label>'+
                                    '<select class="form-control" id="data-type-option-'+ID+'">'+
                                    '<option value="VARCHAR"> '+gettext('Varchar')+'</option>'+
                                    '<option value="INTEGER"> '+gettext('Integer')+' </option>'+
                                    '<option value="FLOAT"> '+gettext('Float')+' </option>'+
                                    '<option value="DATE"> '+gettext('Date')+' </option>'+
                                    '<option value="TIMESTAMP"> '+gettext('Time Stamp')+' </option>'+
                                    '<option value="BOOLEAN"> '+gettext('Boolean')+' </option>'+
                                '</select>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="change-attr-type-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)
                schema = schemaEdge

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                }   

            },100);

            $('#dialog-change-attr-type-'+ID).modal('show')
        })
        
        $('#change-attr-type-accept-'+ID).click(function() {

            var paramsCreateAttr = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val(),
                "data-type-option": $('#data-type-option-'+ID).val()}
            ]}
            
            schemaMod =[...schemaEdge]

            schemaMod.splice(schemaMod.indexOf($('#attr-'+ID).val()), 1)

            schemaMod.push($('#attr-'+ID).val())
           
            paramsCreateAttr['schema'] = schemaMod
            paramsCreateAttr['schema-old'] = schemaEdge

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsCreateAttr, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-change-attr-type-'+ID).modal('hide')

        })

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// CORRECT SPELLING ////

trans_CorrectSpelling = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_CorrectSpelling",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Correct Spelling"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-correct-spelling-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext("Correct Spelling"))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Language')+':</label>'+
                                '<select class="form-control" id="lang-option-'+ID+'">'+
                                    '<option value="es_ES" selected> '+gettext('Spanish')+' - '+gettext('Spain')+'</option>'+
                                    '<option value="en_GB"> '+gettext('English')+' - '+gettext('British')+' </option>'+
                                '</select>'+
                            '</div>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('String attribute to correct')+':</label>'+
                                '<select class="form-control" id="attr-'+ID+'"> </select>'+
                            '</div>'+
                            '<div>'+
                                '<input type="checkbox" id="accent-mark-'+ID+'" value="false" />'+
                                '<label for="checkbox">'+gettext('Correct only the accent marks')+'</label>'+											
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="correct-spelling-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

      $("#accent-mark-"+ID).change(function() {
        if ($('#accent-mark-'+ID).is(':checked')) {
            $('#accent-mark-'+ID).val('true')
        }else{
            $('#accent-mark-'+ID).val('false')
        }
    });

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)
                schema = schemaEdge

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                }   

            },100);

            $('#dialog-correct-spelling-'+ID).modal('show')
        })


        if ($('#accent-mark-'+ID).is(':checked')) {
            $('#accent-mark-'+ID).val('true')
        }else{
            $('#accent-mark-'+ID).val('false')
        }
        
        $('#correct-spelling-accept-'+ID).click(function() {

            var paramsCreateAttr = {"id": ID,
            "parameters": [
                {"attr": (typeof getSelectValueOrStored === 'function'
                    ? getSelectValueOrStored($('#attr-'+ID), ID, 'attr')
                    : $('#attr-'+ID).val()),
                "lang-option": $('#lang-option-'+ID).val(),
                "accent-mark": $('#accent-mark-'+ID).val()}
            ]}
            
            schemaMod =[...schemaEdge]

            schemaMod.push('_corrected')
           
            paramsCreateAttr['schema'] = schemaMod
            paramsCreateAttr['schema-old'] = schemaEdge

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsCreateAttr, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-correct-spelling-'+ID).modal('hide')

        })

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// EXECUTE SQL Postgres///

trans_ExecuteSQL = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_ExecuteSQL",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Execute SQL"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-execute-sql-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Execute SQL'))+'</h4>'+
                    '</div>'+
                        '<div  class="modal-body">'+
                            '<form>'+

                            '<div>'+
                                
                                '<label form="db" class="col-form-label">'+gettext('DB Connection:')+'</label>'+
                                '<select id="db-'+ID+'" class="form-control"></select>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Get schemas')+':</label><br>'+
                                    '<a href="#" id="get-schemas-'+ID+'" class="btn btn-default btn-sm">'+gettext('Get schemas')+'</a>'+
                                '</div>'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">'+gettext('Schema:')+'</label>'+
                                    '<select id="schema-name-'+ID+'" class="form-control"></select>'+
                                '</div>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Get tables')+':</label><br>'+
                                    '<a href="#" id="get-tables-'+ID+'" class="btn btn-default btn-sm">'+gettext('Get tables')+'</a>'+
                                '</div>'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">'+gettext('Table name:')+'</label>'+
                                    '<select id="tablename-'+ID+'" class="form-control"></select>'+
                                '</div>'+
                            '</div>'+
                            '<div style="margin-top:8px; text-align:right">'+
                                '<button type="button" class="btn btn-default btn-sm" id="get-schema-'+ID+'">'+gettext('Get attributes')+'</button>'+
                            '</div>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Attributes from input:')+'</label>'+
                                    '<div id="attrs-values">'+
                                        '<ul id="attrs-values-'+ID+'" class="nav flex-column" style="height:100px;">'+
                                        '</ul>'+
                                    '</div>'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Attributes from new connection:')+'</label>'+
                                    '<div id="attrs-execute-sql">'+
                                        '<ul id="attrs-execute-sql-'+ID+'" class="nav flex-column" style="height:100px;">'+
                                        '</ul>'+
                                    '</div>'+
                                '</div>'+
                            '</div>'+

                            '<div>'+
                                '<label class="col-form-label">'+gettext('Query:')+'</label>'+
                                '<textarea id="query-'+ID+'" rows="4" class="form-control" ></textarea>'+
                            '</div>'+   
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="execute-sql-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        for(i=0;i<dbc.length;i++){

            //if(dbc[i].type == 'PostgreSQL' || dbc[i].type == 'PostGIS'){
                $('#db-'+ID).append(
                    '<option value="'+dbc[i].name+'" data-type = "'+dbc[i].type+'">'+dbc[i].name+'</option>'
                );
            //}
        };

        $('#db-'+ID).on('change', function() {

            if ($(this).find(":selected").data("type") == 'PostgreSQL' || $(this).find(":selected").data("type") == 'PostGIS'){

                $('#get-schemas-'+ID).removeAttr('disabled');
                $('#schema-name-'+ID).prop("disabled",false);
                $('#get-tables-'+ID).removeAttr('disabled');
                $('#tablename-'+ID).prop("disabled",false);
                $('#get-schema-'+ID).removeAttr('disabled');

            } else if ($(this).find(":selected").data("type") == 'Oracle'){

                $('#get-schemas-'+ID).attr('disabled','disabled')
                $('#schema-name-'+ID).prop("disabled",true);
                $('#get-tables-'+ID).attr('disabled','disabled')
                $('#tablename-'+ID).prop("disabled",true);
                $('#get-schema-'+ID).attr('disabled','disabled')

            }
        });

        $('#get-schemas-'+ID).on("click", function(){
                                
            var paramsGetSchemas = {"id": ID,
            "parameters": [
                {"db": $('#db-'+ID).val()}
            ]}

            var formDataGetSchemas = new FormData();
            
            formDataGetSchemas.append('jsonParams', JSON.stringify(paramsGetSchemas))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schemas_name_postgres/',
                data: formDataGetSchemas,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    $('#schema-name-'+ID).empty()
                    get_sch = []

                    for (i = 0; i < data.length; i++){
                        $('#schema-name-'+ID).append('<option>'+data[i]+'</option>')
                        get_sch.push(data[i])


                    }
                }
            })
        });

        $('#get-tables-'+ID).on("click", function(){
                                
            var paramsGetSchemas = {"id": ID,
            "parameters": [
                {"db": $('#db-'+ID).val(),
                "schema-name": $('#schema-name-'+ID).val()}
            ]}

            var formDataGetSchemas = new FormData();
            
            formDataGetSchemas.append('jsonParams', JSON.stringify(paramsGetSchemas))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_table_name_postgres/',
                data: formDataGetSchemas,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {
                    get_tbl = []
                    $('#tablename-'+ID).empty()

                    for (i = 0; i < data.length; i++){
                        $('#tablename-'+ID).append('<option>'+data[i]+'</option>')
                        get_tbl.push(data[i])

                    }
                }
            })
        });



        $('#get-schema-'+ID).click(function() {
            
            var paramsPostgis = {"id": ID,
            "parameters": [
                {"db": $('#db-'+ID).val(),
                "schema-name": $('#schema-name-'+ID).val(),
                "tablename": $('#tablename-'+ID).val(),
                //"query": $('#query-'+ID).val()
            }
            ]}

            var formDataSchemaPostgis = new FormData();
            
            formDataSchemaPostgis.append('jsonParamsPostgres', JSON.stringify(paramsPostgis))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schema_postgresql/',
                data: formDataSchemaPostgis,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    $('#attrs-execute-sql-'+ID).empty()

                    for (i = 0; i < data.length; i++){
                        $('#attrs-execute-sql-'+ID).append('<li class="nav-item"><a class="nav-link active">'+data[i]+'</a></li>')
                    }
                }
            })
        })
        
      var context = this

        icon.on("click", function(){

            if (typeof get_sch === 'undefined'){
                get_sch = []
                $("#schema-name-"+ID+" option").each(function()
                    {  
                        get_sch.push($(this).val())
                    }
                );
            }
    
            if (typeof get_tbl === 'undefined'){
                get_tbl = []
                $("#tablename-"+ID+" option").each(function()
                    {  
                        get_tbl.push($(this).val())
                    }
                );
            }
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                    
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge

                    $('#attrs-values-'+ID).empty()

                    for (i = 0; i < schema.length; i++){
                        $('#attrs-values-'+ID).append('<li class="nav-item"><a class="nav-link active">'+schema[i]+'</a></li>')
                    }
                //this "else" is only for this transformer for selecting attributes
                }else{
                    schema = schemaEdge
                    $('#attrs-values-'+ID).empty()
                    for (i = 0; i < schema.length; i++){
                        $('#attrs-values-'+ID).append('<li class="nav-item"><a class="nav-link active">'+schema[i]+'</a></li>')
                    }
                }

            },100);
            
            $('#dialog-execute-sql-'+ID).modal('show')
            
            // Inicializar CodeMirror para Execute SQL si existe la función
            setTimeout(function() {
                if (typeof window.initEtlSqlEditor === 'function' && !window.etlSqlEditors['query-'+ID]) {
                    window.initEtlSqlEditor('query-'+ID, 'postgres');
                }
                if (typeof window.refreshEtlSqlEditor === 'function') {
                    window.refreshEtlSqlEditor('query-'+ID);
                }
            }, 200);

        });

        $(document).off("dblclick", "#attrs-values-"+ID+" > li > a")

        $(document).on("dblclick", "#attrs-values-"+ID+" > li > a", function(){
            var text = '##'+this.text+'##'
            // Insertar en CodeMirror si está disponible
            if (window.etlSqlEditors && window.etlSqlEditors['query-'+ID]) {
                var editor = window.etlSqlEditors['query-'+ID];
                var doc = editor.getDoc();
                var cursor = doc.getCursor();
                doc.replaceRange(text, cursor);
            } else {
                var textarea = document.getElementById('query-'+ID)
                textarea.value = textarea.value + text
            }

        });

         $(document).off("dblclick", "#attrs-execute-sql-"+ID+" > li > a")

         $(document).on("dblclick", "#attrs-execute-sql-"+ID+" > li > a", function(){
             var text = '"'+this.text+'"'
             // Insertar en CodeMirror si está disponible
             if (window.etlSqlEditors && window.etlSqlEditors['query-'+ID]) {
                 var editor = window.etlSqlEditors['query-'+ID];
                 var doc = editor.getDoc();
                 var cursor = doc.getCursor();
                 doc.replaceRange(text, cursor);
             } else {
                 var textarea = document.getElementById('query-'+ID)
                 textarea.value = textarea.value + text
             }

        });

        $('#execute-sql-accept-'+ID).click(function() {
            // Obtener valor SQL de CodeMirror si está disponible
            var queryValue = (typeof window.getEtlSqlEditorValue === 'function') 
                ? window.getEtlSqlEditorValue('query-'+ID) 
                : $('#query-'+ID).val();

            var paramsExecute= {"id": ID,
            "parameters": [
                {"get_schema-name": get_sch,
                "get_tablename": get_tbl,
                "db": $('#db-'+ID).val(),
                "schema-name": $('#schema-name-'+ID).val(),
                "tablename": $('#tablename-'+ID).val(),
                "query": queryValue}
            ]}

            var formDataSchemaExecute = new FormData();

            type_db = $('#db-'+ID).find(":selected").data("type")

            if (type_db == 'PostgreSQL' || type_db == 'PostGIS'){
                formDataSchemaExecute.append('jsonParamsPostgres', JSON.stringify(paramsExecute))
                url_ = '/gvsigonline/etl/etl_schema_postgresql/'

            } else if (type_db == 'Oracle'){

                paramsExecute['parameters'][0]['checkbox'] = 'true'
                paramsExecute['parameters'][0]['sql'] = queryValue.split('WHERE')[0]
                formDataSchemaExecute.append('jsonParamsOracle', JSON.stringify(paramsExecute))
                url_ = '/gvsigonline/etl/etl_schema_oracle/'
            }

            $.ajax({
                type: 'POST',
                url: url_,
                data: formDataSchemaExecute,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    var schemaMod =[...schemaEdge]
                    
                    for (i = 0; i < data.length; i++){
                        schemaMod.push(data[i])
                    }
                    
                    paramsExecute['schema'] = schemaMod
                    isAlreadyInCanvas(jsonParams, paramsExecute, ID)
                    paramsExecute['schema-old'] = schemaEdge

                    passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
                    if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

                }
            })
            
            isAlreadyInCanvas(jsonParams, paramsExecute, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-execute-sql-'+ID).modal('hide')

        })


    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 
                 entity.id = e.id;
                 
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// CREATE ATTRIBUTE ////

trans_CreateAttr = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_CreateAttr",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Create Attribute"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-create-attr-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext("Create Attribute"))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-5">'+
                                    '<label class="col-form-label">'+gettext("New attribute:")+'</label>'+
                                    '<input id="attr-'+ID+'" type="text" size="40" value="_newattr" class="form-control" pattern="[A-Za-z]{3}" placeholder="'+gettext('New attribute name')+'">'+
                                '</div>'+
                                '<div class="col-md-2">'+
                                    '<label class="col-form-label">'+gettext('Data type:')+'</label>'+
                                    '<select class="form-control" id="data-type-'+ID+'">'+
                                        '<option value="VARCHAR"> '+gettext('Varchar')+'</option>'+
                                        '<option value="INTEGER"> '+gettext('Integer')+' </option>'+
                                        '<option value="FLOAT"> '+gettext('Float')+' </option>'+
                                        '<option value="DATE"> '+gettext('Date')+' </option>'+
                                        '<option value="TIMESTAMP"> '+gettext('Time Stamp')+' </option>'+
                                        '<option value="BOOLEAN"> '+gettext('Boolean')+' </option>'+
                                    '</select>'+
                                '</div>'+
                                '<div class="col-md-5">'+
                                    '<label class="col-form-label">'+gettext("Value:")+'</label>'+
                                    '<input id="value-'+ID+'" type="text" size="40" value="" class="form-control" pattern="[A-Za-z]{3}" placeholder="'+gettext('New attribute value')+'">'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="create-attr-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)
                schema = schemaEdge

            },100);
            

            $('#dialog-create-attr-'+ID).modal('show')
        })

        $('#create-attr-accept-'+ID).click(function() {

            var paramsCreateAttr = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val(),
                "value": $('#value-'+ID).val(),
                "data-type": $('#data-type-'+ID).val()}
            ]}
            
            schemaMod =[...schemaEdge]
            
            schemaMod.push($('#attr-'+ID).val())
           
            paramsCreateAttr['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsCreateAttr, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-create-attr-'+ID).modal('hide')

        })

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// EXPOSE ATTRIBUTE ////

trans_ExposeAttr = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_ExposeAttr",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Expose Attributes"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-expose-attr-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext("Expose Attribute"))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div >'+
                                '<label class="col-form-label">'+gettext("Attribute to expose:")+'</label>'+
                                '<input id="attr-'+ID+'" type="text" size="40" value="" class="form-control" pattern="[A-Za-z]{3}" placeholder="'+gettext('Write attributes to expose separated by space')+'">'+
                            '</div>'+
                            ''+
                            '<button type="button" style="float: right;" class="btn btn-default btn-sm" id="quit-'+ID+'"><i class="fa fa-minus" aria-hidden="true"></i></button>'+
                            '<button type="button" style="float: right;" class="btn btn-default btn-sm" id="add-'+ID+'"><i class="fa fa-plus" aria-hidden="true"></i></button>'+
                            ''+
                            '<div>'+
                                '<input id="attrs-'+ID+'" type="text" size="40" value="" class="form-control" pattern="[A-Za-z]{3}" >'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="expose-attr-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

      $('#attrs-'+ID).attr('disabled', true)

      var input = $("#attrs-"+ID)

      $( "#add-"+ID ).click(function() {

          if (input.val() == ''){
              input.val($("#attr-"+ID).val())
          }else{
              input.val(input.val() +' '+ $("#attr-"+ID).val())
          }

      });

      $( "#quit-"+ID ).click(function() {
          
          attr = $("#attrs-"+ID).val().split(" ")
          attr.pop()
          attr = attr.join(" ")

          $("#attrs-"+ID).val(attr)

        });

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)
                schema = schemaEdge

            },100);
            

            $('#dialog-expose-attr-'+ID).modal('show')
        })

        $('#expose-attr-accept-'+ID).click(function() {
            
            schemaMod =[...schemaEdge]
            
            newSchemaAttr = $('#attrs-'+ID).val().split(" ")
            
            for(i=0;i<newSchemaAttr.length;i++){
                if(schemaMod.includes(newSchemaAttr[i]) == false){
                    schemaMod.push(newSchemaAttr[i])
                }
            };

            var paramsExposeAttr = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val(),
                "attrs": $('#attrs-'+ID).val(),
                "schema": schemaMod}
            ]}

            
           
            paramsExposeAttr['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsExposeAttr, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-expose-attr-'+ID).modal('hide')

        })

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// FILTERING////

trans_Filter = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Filter",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Filter"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-filter-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Filter'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-5">'+
                                    '<label class="col-form-label">'+gettext('Attribute:')+'</label>'+
                                    '<select class="form-control" id="attr-'+ID+'"> </select>'+
                                '</div>'+
                                '<div class="col-md-2">'+
                                    '<label class="col-form-label">'+gettext('Operator:')+'</label>'+
                                    '<select class="form-control" id="option-'+ID+'">'+
                                        '<option value="="> = </option>'+
                                        '<option value="!="> != </option>'+
                                        '<option value="<"> < </option>'+
                                        '<option value=">"> > </option>'+
                                        '<option value="<="> <= </option>'+
                                        '<option value=">="> >= </option>'+
                                        '<option value="starts-with">'+gettext('Starts with')+'</option>'+
                                        '<option value="ends-with">'+gettext('Ends with')+'</option>'+
                                        '<option value="contains">'+gettext('Contains')+'</option>'+
                                    '</select>'+
                                '</div>'+
                                '<div class="col-md-5">'+
                                    '<label class="col-form-label">'+gettext('Value:')+'</label>'+
                                    '<input id="value-'+ID+'" type="text" size="40" value="" class="form-control" pattern="[A-Za-z]{3}" placeholder="'+gettext('New attribute value')+'">'+
                                '</div>'+
                            '</div>'+
                            '<div>'+
                                '<button type="button" style="float: right;" class="btn btn-default btn-sm" id="add-'+ID+'"><i class="fa fa-plus" aria-hidden="true"></i></button>'+
                                '<button type="button" style="float: right;" class="btn btn-default btn-sm" value = "AND" id="and-'+ID+'">AND</button>'+
                                '<button type="button" style="float: right;" class="btn btn-default btn-sm" value = "OR" id="or-'+ID+'">OR</button>'+
                                
                            '</div>'+
                            '<div>'+
                                '<label form="" class="col-form-label">'+gettext('Composite Filter:')+'</label>'+
                                '<input id="filter-expression-'+ID+'" type="text" size="40" value="" class="form-control" pattern="[A-Za-z]{3}" >'+
                            '</div>'+
                            '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="filter-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

      var context = this

        icon.on("click", function(){

            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge

                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                }

            },100);

            $('#dialog-filter-'+ID).modal('show')
        })

        var input = $("#filter-expression-"+ID)

        $( "#add-"+ID ).click(function() {

            if($("#option-"+ID).val() == 'starts-with'){
                input.val(input.val() + '"'+$("#attr-"+ID).val()+'" ' + "LIKE '"+$("#value-"+ID).val()+"%' " )

            }else if($("#option-"+ID).val() == 'ends-with'){
                input.val(input.val() + '"'+$("#attr-"+ID).val()+'" ' + "LIKE '%"+$("#value-"+ID).val()+"' " )

            }else if($("#option-"+ID).val() == 'contains'){
                input.val(input.val() + '"'+$("#attr-"+ID).val()+'" ' + "LIKE '%"+$("#value-"+ID).val()+"%' " )
                
            }else if($("#value-"+ID).val() == 'NULL'){
                if($("#option-"+ID).val() == '='){
                    input.val(input.val() + '"'+$("#attr-"+ID).val()+'" IS '+$("#value-"+ID).val()+" " )
                }else if($("#option-"+ID).val() == '!='){
                    input.val(input.val() + '"'+$("#attr-"+ID).val()+'" IS NOT '+$("#value-"+ID).val()+" " )
                }else {
                    input.val(input.val() + '"'+$("#attr-"+ID).val()+'" ' + $("#option-"+ID).val() + " "+$("#value-"+ID).val()+" " )
                }
            }else {
                input.val(input.val() + '"'+$("#attr-"+ID).val()+'" ' + $("#option-"+ID).val() + " '"+$("#value-"+ID).val()+"' " )

            }

        });

        $( "#and-"+ID ).click(function() {
            input.val(input.val()+'AND ') 

        });

        $( "#or-"+ID ).click(function() {
            input.val(input.val()+'OR ') 

        });

        $('#filter-accept-'+ID).click(function() {

            var paramsFilter = {"id": ID,
            "parameters": [
            {"attr": $('#attr-'+ID).val(),
            "option": $('#option-'+ID).val(),
            "value": $('#value-'+ID).val(),
            "filter-expression": input.val()}
            ]}
            
            paramsFilter['schema-old'] = schemaEdge
            paramsFilter['schema'] = schema

            passSchemaToEdgeConnected(ID, listLabel, schema, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsFilter, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-filter-'+ID).modal('hide')

        })

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("True"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label3 =new draw2d.shape.basic.Label({
            text:gettext("False"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

         var output1 = label2.createPort("output");
         output1.setName("output_"+label2.id);

	     var output2= label3.createPort("output");
         output2.setName("output_"+label3.id);


	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
             this.add(label3, null, optionalIndex+1);

	     }
	     else{
             this.add(label1);
             this.add(label2);
             this.add(label3);
         }
         
         listLabel.push([this.id, [input.name], [output1.name, output2.name]])

	     return label1, label2, label3;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// INTERSECTION ////

trans_Intersection = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Intersection",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Intersection"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-intersection-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Intersection'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<input type="checkbox" name="merge" id="self-intersect-'+ID+'" value=""/>'+
                                '<label for="checkbox">'+gettext('Self intersect layer (Use only data from main input)')+'</label>'+                         
                            '</div>'+
                            '<div>'+
                                '<input type="checkbox" name="merge" id="merge-'+ID+'" value=""/>'+
                                '<label for="checkbox">'+gettext('Merge attributes of the secondary input to the final output')+'</label>'+                         
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="intersection-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        var context = this

        $("#self-intersect-"+ID).change(function() {
            if ($('#self-intersect-'+ID).is(':checked')) {
                $('#self-intersect-'+ID).val('true')
                $('#merge-'+ID).val('')
                $('#merge-'+ID).prop('checked', false)
                $('#merge-'+ID).prop('disabled', true)
            }else{
                $('#self-intersect-'+ID).val('')
                $('#merge-'+ID).prop('disabled', false)
            }
        });

        $("#merge-"+ID).change(function() {
            if ($('#merge-'+ID).is(':checked')) {
                $('#merge-'+ID).val('true')
                $('#self-intersect-'+ID).val('')
                $('#self-intersect-'+ID).prop('checked', false)
                $('#self-intersect-'+ID).prop('disabled', true)
            }else{
                $('#merge-'+ID).val('')
                $('#self-intersect-'+ID).prop('disabled', false)
            }
        });

        icon.on("click", function(){
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

            },100);

            $('#dialog-intersection-'+ID).modal('show')

        });

        $('#intersection-accept-'+ID).click(function() {


            if ($('#self-intersect-'+ID).is(':checked')) {
                $('#self-intersect-'+ID).val('true')
            }else{
                $('#self-intersect-'+ID).val('')
            }

            if ($('#merge-'+ID).is(':checked')) {
                $('#merge-'+ID).val('true')

                if (Array.isArray(schemaEdge[0])){

                    chars = schemaEdge[0].concat(schemaEdge[1])

                    let unique = chars.filter((c, index) => {
                        return chars.indexOf(c) === index;
                    });

                    schemaMod = unique

                }
                else{
                    schemaMod = [...schemaEdge]
                }

            }else{

                $('#merge-'+ID).val('')

                if (Array.isArray(schemaEdge[0])){
                    schemaMod = schemaEdge[0]
                }
                else{
                    schemaMod = [...schemaEdge]
                }
            }

            var paramsInter = {"id": ID,
            "parameters": [
                {"self-intersect": $('#self-intersect-'+ID).val(),
                "merge": $('#merge-'+ID).val(),
                "schema": schemaEdge}
            ]}

            paramsInter['schema-old'] = schemaEdge
            paramsInter['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schema, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsInter, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-intersection-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Main"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Secondary"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:10, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label3 =new draw2d.shape.basic.Label({
            text:gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

         var input2 = label2.createPort("input");
         input2.setName("input_"+label2.id);

	     var output= label3.createPort("output");
         output.setName("output_"+label3.id);


	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
             this.add(label3, null, optionalIndex+1);

	     }
	     else{
             this.add(label1);
             this.add(label2);
             this.add(label3);
         }
         
         listLabel.push([this.id, [input.name, input2.name], [output.name]])

	     return label1, label2, label3;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// SPATIALLY RELATE ////

trans_SpatialRel = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_SpatialRel",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Spatial Relation"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-spatial-rel-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Spatial Relation'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Spatial Relation')+':</label>'+
                                '<select class="form-control" id="option-'+ID+'">'+
                                    '<option value="ST_CONTAINS">'+gettext('Main')+' '+gettext('Contains')+' '+gettext('Secondary')+'</option>'+
                                    '<option value="ST_EQUALS">'+gettext('Main')+' '+gettext('Equals')+' '+gettext('Secondary')+'</option>'+
                                    '<option value="ST_INTERSECTS">'+gettext('Main')+' '+gettext('Intersects')+' '+gettext('Secondary')+'</option>'+
                                    '<option value="ST_TOUCHES">'+gettext('Main')+' '+gettext('Touches')+' '+gettext('Secondary')+'</option>'+                                    
                                    '<option value="ST_WITHIN">'+gettext('Main')+' '+gettext('Within')+' '+gettext('Secondary')+'</option>'+
                                '</select>'+                  
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="spatial-rel-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

      var context = this

        icon.on("click", function(){
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

            },100);

            $('#dialog-spatial-rel-'+ID).modal('show')

        });

        $('#spatial-rel-accept-'+ID).click(function() {

            var paramsSpatialRel = {"id": ID,
            "parameters": [
            {"option": $('#option-'+ID).val()}
            ]}
            
            schemaMod =[...schemaEdge[0]]
            
            schemaMod.push('_related')
           
            paramsSpatialRel['schema-old'] = schemaEdge
            paramsSpatialRel['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsSpatialRel, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-spatial-rel-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Main"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Secondary"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:10, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label3 =new draw2d.shape.basic.Label({
            text:gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

         var input2 = label2.createPort("input");
         input2.setName("input_"+label2.id);

	     var output= label3.createPort("output");
         output.setName("output_"+label3.id);


	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
             this.add(label3, null, optionalIndex+1);

	     }
	     else{
             this.add(label1);
             this.add(label2);
             this.add(label3);
         }
         
         listLabel.push([this.id, [input.name, input2.name], [output.name]])

	     return label1, label2, label3;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// CLUSTERING ////

trans_Cluster = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Cluster",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Clustering"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-cluster-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Clustering'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Algorithm')+':</label>'+
                                '<select class="form-control" id="option-'+ID+'">'+
                                    '<option value="ST_ClusterDBSCAN">'+gettext('DBSCAN')+'</option>'+
                                    '<option value="ST_ClusterKMeans">'+gettext('K-means')+'</option>'+
                                '</select>'+                  
                            '</div>'+
                            '<div id="dbscanoptions">'+
                                '<div class="row" style="margin-top:8px">'+
                                    '<div class="col-md-6">'+
                                        '<label class="col-form-label">'+gettext('Desire distance')+':</label>'+
                                        '<input id="eps-'+ID+'" type="number" value="50.0" min="0" step="0.01" size="40" class="form-control" pattern="[A-Za-z]{3}">'+
                                    '</div>'+
                                    '<div class="col-md-6">'+
                                        '<label class="col-form-label">'+gettext('Density (Minimum points)')+':</label>'+
                                        '<input id="minpoints-'+ID+'" type="number" value="5" min="1" step="1" size="40" class="form-control" pattern="[A-Za-z]{3}">'+
                                    '</div>'+
                                '</div>'+
                            '</div>'+
                            '<div id="kmeansoptions">'+
                                '<div class="row" style="margin-top:8px">'+
                                    '<div class="col-md-4">'+
                                        '<label class="col-form-label">'+gettext('Number of clusters')+':</label>'+
                                        '<input id="number-clusters-'+ID+'" type="number" value="5" min="1" step="1" size="40" class="form-control" pattern="[A-Za-z]{3}">'+
                                    '</div>'+
                                    '<div class="col-md-4">'+
                                        '<label class="col-form-label">'+gettext('Maximum radius')+':</label>'+
                                        '<input id="max-radius-'+ID+'" type="text" value="0.0" size="40" class="form-control">'+
                                    '</div>'+
                                    '<div class="col-md-4">'+
                                        '<label class="col-form-label">'+gettext('Weight attribute')+':</label>'+
                                        '<select class="form-control" id="attr-'+ID+'"></select>'+
                                    '</div>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="cluster-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

      var context = this


      $("#option-"+ID).change(function() {
        if($("#option-"+ID).val() == 'ST_ClusterKMeans'){

            $("#dbscanoptions").slideUp("slow");
            $("#kmeansoptions").slideDown("slow");

        }else if($("#option-"+ID).val() == 'ST_ClusterDBSCAN'){

            $("#dbscanoptions").slideDown("slow");
            $("#kmeansoptions").slideUp("slow");

        }
    });

        icon.on("click", function(){
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                schemaEdge = ['-'].concat(schemaEdge)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                }

            },100);

            if($("#option-"+ID).val() == 'ST_ClusterKMeans'){

                $("#dbscanoptions").slideUp("slow");
                $("#kmeansoptions").slideDown("slow");
    
            }else if($("#option-"+ID).val() == 'ST_ClusterDBSCAN'){
    
                $("#dbscanoptions").slideDown("slow");
                $("#kmeansoptions").slideUp("slow");
    
            }

            $('#dialog-cluster-'+ID).modal('show')

        });

        $('#cluster-accept-'+ID).click(function() {

            var paramsSpatialRel = {"id": ID,
            "parameters": [
            {"option": $('#option-'+ID).val(),
            "eps": $('#eps-'+ID).val(),
            "minpoints": $('#minpoints-'+ID).val(),
            "number-clusters": $('#number-clusters-'+ID).val(),
            "max-radius": $('#max-radius-'+ID).val(),
            "attr": $('#attr-'+ID).val()}
            ]}
            
            schemaMod =[...schemaEdge]

            schemaMod.push('_cluster');
            schemaMod.push('_cluster_rmse');
            schemaMod.push('_distance_to_centroid');
            schemaMod.shift();
            paramsSpatialRel['schema-old'] = schemaEdge
            paramsSpatialRel['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsSpatialRel, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-cluster-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });


        var label3 =new draw2d.shape.basic.Label({
            text:gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label3.createPort("output");
         output.setName("output_"+label3.id);


	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label3, null, optionalIndex+1);

	     }
	     else{
             this.add(label1);
             this.add(label3);
         }
         
         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label3;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});


//// DIFFERENCE ////

trans_Difference = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Difference",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Difference"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

      var context = this

        icon.on("click", function(){
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (Array.isArray(schemaEdge)){
                    schemaMod = schemaEdge[0]
                }
                else{
                    schemaMod = [...schemaEdge]
                }

                var paramsDiff = {"id": ID,
                    "parameters": [
                    {"schema": schemaMod}
                ]}
    
                paramsDiff['schema-old'] = schemaEdge
                paramsDiff['schema'] = schemaMod
    
                passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
    
                isAlreadyInCanvas(jsonParams, paramsDiff, ID)
                if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
    
                icon.setColor('#4682B4')

            },100);
            
        });


            

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Main"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Secondary"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:10, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label3 =new draw2d.shape.basic.Label({
            text:gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

         var input2 = label2.createPort("input");
         input2.setName("input_"+label2.id);

	     var output= label3.createPort("output");
         output.setName("output_"+label3.id);


	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
             this.add(label3, null, optionalIndex+1);

	     }
	     else{
             this.add(label1);
             this.add(label2);
             this.add(label3);
         }
         
         listLabel.push([this.id, [input.name, input2.name], [output.name]])

	     return label1, label2, label3;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// VORONOIPOLYGONS ////

trans_Voronoi = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Voronoi",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Voronoi Diagram"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-voronoi-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Voronoi Diagram')+ ' ('+gettext('Thiessen Polygons')+')')+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<label class="col-form-label">'+gettext('Tolerance')+':</label>'+
                            '<input id="tolerance-'+ID+'" type="number" value="0.0" min="0" step="0.001" class="form-control" >'+
                            '<label class="col-form-label">'+gettext('Note')+':</label>'+' '+ gettext('Returns a collection of polygons without attributes. If the geometry only contains one vertex it will return an empty geometry. If you want a diagram of all the flow records, try to do a geometry union first.')+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="voronoi-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                }

            },100);

            $('#dialog-voronoi-'+ID).modal('show')

        });

        $('#voronoi-accept-'+ID).click(function() {

            var paramsVoronoi = {"id": ID,
            "parameters": [
                {"tolerance": $('#tolerance-'+ID).val()}
            ]}

            schemaMod =[]

            paramsVoronoi['schema'] = schemaMod
            paramsVoronoi['schema-old'] = schemaEdge

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsVoronoi, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-voronoi-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

/// KEEP ATTRIBUTE ////

trans_KeepAttr = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_KeepAttr",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Keep Attribute"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-keep-attr-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext("Keep Attribute"))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<label for="attr" class="col-form-label">'+gettext("Attribute to keep:")+'</label>'+
                            '<select class="form-control" size="8" multiple id="attr-'+ID+'"> </select>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext("Close")+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="keep-attr-accept-'+ID+'">'+gettext("Accept")+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>');
    
        

      var context = this

        icon.on("click", function(){

            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))

                    // Inicializa Select2 si aún no está activo (refillSelectPreserving lo recrea si ya existía)
                    if (!$('#attr-' + ID).data('select2')) {
                        $('#attr-' + ID).select2({
                            tags: true,
                            tokenSeparators: [',', ' '],
                            placeholder: gettext("Select or type options"),
                            width: '100%'
                        });
                    }

                }

            },100);

            $('#dialog-keep-attr-'+ID).modal('show')

        });

        $('#keep-attr-accept-'+ID).click(function() {

            var paramsKeep = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val()}
            ]}

            schemaMod =$('#attr-'+ID).val()

            paramsKeep['schema-old'] = schemaEdge
            paramsKeep['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            
            isAlreadyInCanvas(jsonParams, paramsKeep, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-keep-attr-'+ID).modal('hide')

        });

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
	     }

         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// REPROJECT ////

trans_Reproject = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Reproject",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Reproject"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        //adding dialog for choosing parameters of the transformer
        $('#canvas-parent').append('<div id="dialog-reproject-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Reproject'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext("Source EPSG:")+'</label>'+
                                    '<select id="source-epsg-'+ID+'" class="form-control">'+
                                        '<option value="">'+gettext("Empty to read from input layer")+'</option>'+
                                    '</select>'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext("Target EPSG:")+'</label>'+
                                    '<select id="target-epsg-'+ID+'" class="form-control">'+
                                        '<option value="">------</option>'+
                                    '</select>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="reproject-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        for(i=0;i<srs.length;i++){

            epsg = srs[i].code.split(":")[1]

            $('#source-epsg-'+ID).append(
                '<option value="'+epsg+'">'+srs[i].code+' - '+srs[i].title+'</option>'
            );

            $('#target-epsg-'+ID).append(
                '<option value="'+epsg+'">'+srs[i].code+' - '+srs[i].title+'</option>'
            );

        }

      var context = this

        icon.on("click", function(){

            setTimeout(function(){
                
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                //get schema from the edge
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

            },100);
            

            $('#dialog-reproject-'+ID).modal('show')

        });

        $('#reproject-accept-'+ID).click(function() {

            //parameters selected to json
            var paramsReproject = {"id": ID,
            "parameters": [
            {"source-epsg": $('#source-epsg-'+ID).val(),
            "target-epsg": $('#target-epsg-'+ID).val() }
            ]}
            
            //updating schema-old and schema parameters in json
            paramsReproject['schema-old'] = schemaEdge
            paramsReproject['schema'] = schemaEdge

            //add the schema to a later edge if it exists
            passSchemaToEdgeConnected(ID, listLabel, schemaEdge, context.canvas)
            
            //check if parameters are already in json canvas
            isAlreadyInCanvas(jsonParams, paramsReproject, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            //set red color to another in order to know if parameters are checked
            icon.setColor('#4682B4')
            
            $('#dialog-reproject-'+ID).modal('hide')

        });

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// GET CADASTRAL GEOMETRY ////

trans_CadastralGeom = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_CadastralGeom",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Cadastral Geom."), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

      var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        //adding dialog for choosing parameters of the transformer
        $('#canvas-parent').append('<div id="dialog-cadastral-geom-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Cadastral Geometry'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<label form="attr" class="col-form-label">'+gettext('Cadastral Reference Attribute (output in EPSG - 4326):')+'</label>'+
                            '<select class="form-control" id="attr-'+ID+'"> </select>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="cadastral-geom-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        icon.on("click", function(){

            setTimeout(function(){
                
                try{
                    // if it's not the first time opening parameters dialog
                    //json figure task will has already the schemas
                    //old is the schema that came from the edge
                    //the other one is result schema depending of parameters chosen
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                //get schema from the edge
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                //if edge schema and old schema is not the same is the first time you open parameters or
                //something was changed in the edge so we hace to create a new schema option
                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                }

            },100);
            

            $('#dialog-cadastral-geom-'+ID).modal('show')

        });

        $('#cadastral-geom-accept-'+ID).click(function() {

            //parameters selected to json
            var paramsCadGeom = {"id": ID,
            "parameters": [
            {"attr": $('#attr-'+ID).val()}
            ]}

            //updating schema-old and schema parameters in json
            paramsCadGeom['schema-old'] = schemaEdge
            paramsCadGeom['schema'] = schemaEdge

            //add the schema to a later edge if it exists
            passSchemaToEdgeConnected(ID, listLabel, schemaEdge, context.canvas)
            
            //check if parameters are already in json canvas
            isAlreadyInCanvas(jsonParams, paramsCadGeom, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            //set red color to another in order to know if parameters are checked
            icon.setColor('#4682B4')
            
            $('#dialog-cadastral-geom-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});


//// CADASTRAL DATA ////
// Catálogo de datos de Catastro (se pide una vez al servidor, ya traducido)
var etlCadastralCatalog = null;

function etlCadastralRequest(ref, onDone){
    var formData = new FormData();
    if (ref){
        formData.append('ref', ref);
    }
    $.ajax({
        type: 'POST',
        url: '/gvsigonline/etl/etl_cadastral_data/',
        data: formData,
        beforeSend: function(xhr){
            xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
        },
        cache: false,
        contentType: false,
        processData: false,
        success: function(data){
            if (data && data.catalog){
                etlCadastralCatalog = data.catalog;
            }
            onDone(data || {});
        },
        error: function(){
            onDone({probe: {error: gettext('The Cadastre did not respond. Try again later.')}});
        }
    });
}

trans_CadastralData = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_CadastralData",

    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));

        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Cadastral Data"),
            stroke:1,
            fontColor:"#ffffff",
            bold:true,
            bgColor:"#71c7ec",
            radius: this.getRadius(),
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });

        var icon = new draw2d.shape.icon.Gear({
            minWidth:13,
            minHeight:13,
            width:13,
            height:13,
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var context = this
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-cadastral-data-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog modal-lg etl-pgout etl-cadastral" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="'+gettext('Close')+'">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('Cadastral Data'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<section class="etl-form-section">'+
                                '<div class="etl-form-field">'+
                                    '<label for="attr-'+ID+'">'+gettext('Cadastral reference attribute')+'</label>'+
                                    '<select class="form-control" id="attr-'+ID+'" data-testid="geoetl-cadastral-attr"> </select>'+
                                    '<p class="etl-form-help">'+gettext('Reference of 20 characters (property) or 14 (parcel). Several references in the same value are added up.')+'</p>'+
                                '</div>'+
                                '<div class="etl-form-field">'+
                                    '<label for="property-option-'+ID+'">'+gettext('Property type')+'</label>'+
                                    '<select class="form-control" id="property-option-'+ID+'" data-testid="geoetl-cadastral-type">'+
                                        '<option value="both">'+gettext('Urban and rustic')+'</option>'+
                                        '<option value="urban">'+gettext('Urban')+'</option>'+
                                        '<option value="rustic">'+gettext('Rustic')+'</option>'+
                                    '</select>'+
                                    '<p class="etl-form-help">'+gettext('Only filters the list of data. All the references are queried when running.')+'</p>'+
                                '</div>'+
                            '</section>'+
                            '<section class="etl-form-section">'+
                                '<h5 class="etl-form-section__title">'+gettext('Try with a reference')+'</h5>'+
                                '<div class="etl-form-inline">'+
                                    '<input type="text" class="form-control etl-form-inline__grow" id="sample-ref-'+ID+'" maxlength="40" aria-label="'+gettext('Sample cadastral reference')+'" placeholder="'+gettext('Sample cadastral reference')+'" data-testid="geoetl-cadastral-sample">'+
                                    '<button type="button" class="btn btn-default btn-sm" id="cadastral-data-probe-'+ID+'" data-testid="geoetl-cadastral-probe">'+gettext('Try')+'</button>'+
                                '</div>'+
                                '<p class="etl-form-help" id="cadastral-data-status-'+ID+'" aria-live="polite"></p>'+
                            '</section>'+
                            '<section class="etl-form-section">'+
                                '<h5 class="etl-form-section__title">'+gettext('Data to add')+'</h5>'+
                                '<p class="etl-form-help">'+gettext('Tick the data and write the name of the new column (up to 10 characters if you are going to export to Shape).')+'</p>'+
                                '<div id="cadastral-data-fields-'+ID+'" class="etl-cadastral__fields" data-testid="geoetl-cadastral-fields"></div>'+
                                '<div id="cadastral-data-paths-'+ID+'" class="etl-cadastral__fields"></div>'+
                            '</section>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="cadastral-data-accept-'+ID+'" data-testid="geoetl-cadastral-accept">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        var lastProbe = null;

        // Campos guardados: {clave o ruta: columna}
        var storedSelection = function(){
            var stored = getStoredParamValue(ID, 'fields') || [];
            var byKey = {}, byPath = {};
            for (var i = 0; i < stored.length; i++){
                if (stored[i].key){ byKey[stored[i].key] = stored[i].column; }
                else if (stored[i].path){ byPath[stored[i].path] = stored[i].column; }
            }
            return {byKey: byKey, byPath: byPath};
        };

        // Selección actual de la ventana (para no perderla al refiltrar o al probar)
        var currentSelection = function(){
            var sel = {byKey: {}, byPath: {}};
            $('#dialog-cadastral-data-'+ID+' .etl-cadastral__row').each(function(){
                var row = $(this);
                if (!row.find('input[type=checkbox]').prop('checked')){ return; }
                var column = $.trim(row.find('input[type=text]').val());
                if (row.data('key')){ sel.byKey[row.data('key')] = column; }
                else if (row.data('path')){ sel.byPath[row.data('path')] = column; }
            });
            return sel;
        };

        var makeRow = function(kind, id, label, column, checked, sample){
            var uid = 'cad-'+ID+'-'+String(id).replace(/[^A-Za-z0-9_]/g, '_');
            var row = $('<div class="etl-cadastral__row"></div>').data(kind, id);
            var check = $('<label class="etl-check"></label>').attr('for', uid);
            check.append($('<input type="checkbox">').attr('id', uid).prop('checked', !!checked));
            check.append($('<span></span>').text(label));
            row.append(check);
            row.append($('<input type="text" class="form-control input-sm" maxlength="63">')
                .val(column).attr('aria-label', gettext('Column name')+': '+label));
            var sampleText = sample === undefined || sample === null ? '' : String(sample);
            row.append($('<span class="etl-cadastral__sample"></span>').text(sampleText).attr('title', sampleText));
            return row;
        };

        var renderFields = function(selection){
            var box = $('#cadastral-data-fields-'+ID).empty();
            if (!etlCadastralCatalog){ return; }
            var type = $('#property-option-'+ID).val() || 'both';
            var values = lastProbe && lastProbe.values ? lastProbe.values : {};
            var group = null;
            for (var i = 0; i < etlCadastralCatalog.length; i++){
                var item = etlCadastralCatalog[i];
                var checked = Object.prototype.hasOwnProperty.call(selection.byKey, item.key);
                // El filtro no oculta lo que ya está elegido
                if (type !== 'both' && item.scope !== 'both' && item.scope !== type && !checked){ continue; }
                if (item.group !== group){
                    group = item.group;
                    box.append($('<div class="etl-cadastral__group"></div>').text(item.group_label));
                }
                box.append(makeRow('key', item.key, item.label, checked ? selection.byKey[item.key] : item.key, checked, values[item.key]));
            }
        };

        var renderPaths = function(selection){
            var box = $('#cadastral-data-paths-'+ID).empty();
            var paths = lastProbe && lastProbe.paths ? lastProbe.paths : [];
            var shown = {};
            var rows = [];
            for (var i = 0; i < paths.length; i++){
                shown[paths[i].path] = true;
                var checked = Object.prototype.hasOwnProperty.call(selection.byPath, paths[i].path);
                var column = checked ? selection.byPath[paths[i].path] : paths[i].path.split('/').pop();
                rows.push(makeRow('path', paths[i].path, paths[i].path, column, checked, paths[i].value));
            }
            // Rutas elegidas que la referencia de prueba no trae
            Object.keys(selection.byPath).forEach(function(path){
                if (!shown[path]){
                    rows.push(makeRow('path', path, path, selection.byPath[path], true));
                }
            });
            if (rows.length){
                box.append($('<div class="etl-cadastral__group"></div>').text(gettext('Other fields of the response')));
                box.append(rows);
            }
        };

        var render = function(selection){
            renderFields(selection);
            renderPaths(selection);
        };

        icon.on("click", function(){

            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{
                    schema=[]
                    schemaOld =[]
                }
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)
                schema = schemaEdge
                refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
            },100);

            var selection = storedSelection();
            if (etlCadastralCatalog){
                render(selection);
            } else {
                $('#cadastral-data-status-'+ID).text(gettext('Loading...'));
                etlCadastralRequest('', function(){
                    $('#cadastral-data-status-'+ID).text('');
                    render(selection);
                });
            }

            $('#dialog-cadastral-data-'+ID).modal('show')
        });

        $('#property-option-'+ID).change(function(){
            render(currentSelection());
        });

        $('#cadastral-data-probe-'+ID).click(function(){
            var ref = $.trim($('#sample-ref-'+ID).val());
            var status = $('#cadastral-data-status-'+ID);
            if (!ref){
                status.text(gettext('Enter one cadastral reference of 14 or 20 characters.'));
                return;
            }
            var selection = currentSelection();
            status.text(gettext('Querying the Cadastre...'));
            etlCadastralRequest(ref, function(data){
                var probe = data.probe || {};
                if (probe.error && !probe.values){
                    status.text(probe.error);
                    return;
                }
                lastProbe = probe;
                var msg = probe.error ? probe.error : gettext('Values of the reference {}').replace('{}', probe.ref);
                var type = $('#property-option-'+ID).val();
                var classes = probe.classes || [];
                if (type === 'urban' && classes.indexOf('RU') !== -1){
                    msg += '. ' + gettext('This reference is rustic and you have chosen urban.');
                } else if (type === 'rustic' && classes.indexOf('UR') !== -1){
                    msg += '. ' + gettext('This reference is urban and you have chosen rustic.');
                }
                status.text(msg);
                render(selection);
            });
        });

        $('#cadastral-data-accept-'+ID).click(function() {

            var fields = [];
            var used = {};
            var error = null;
            $('#dialog-cadastral-data-'+ID+' .etl-cadastral__row').each(function(){
                var row = $(this);
                if (error || !row.find('input[type=checkbox]').prop('checked')){ return; }
                var column = $.trim(row.find('input[type=text]').val());
                if (!/^[A-Za-z_][A-Za-z0-9_]{0,62}$/.test(column)){
                    error = gettext('Column name not valid:') + ' ' + (column || '""');
                    return;
                }
                if (used[column.toLowerCase()]){
                    error = gettext('Column name repeated:') + ' ' + column;
                    return;
                }
                used[column.toLowerCase()] = true;
                if (row.data('key')){ fields.push({"key": row.data('key'), "column": column}); }
                else { fields.push({"path": row.data('path'), "column": column}); }
            });
            if (!error && !fields.length){
                error = gettext('Choose at least one piece of data from the Cadastre.');
            }
            var attrValue = getSelectValueOrStored($('#attr-'+ID), ID, 'attr');
            if (!error && fields.some(function(f){ return f.column === attrValue; })){
                error = gettext('A new column cannot have the name of the reference attribute.');
            }
            if (error){
                messageBox.show('warning', error);
                return;
            }

            var paramsCadData = {"id": ID,
            "parameters": [
                {"attr": attrValue,
                 "property-option": $('#property-option-'+ID).val(),
                 "sample-ref": $.trim($('#sample-ref-'+ID).val()),
                 "fields": fields}
            ]}

            // Las columnas que ya llegan con el mismo nombre se sustituyen (van al final)
            var newCols = fields.map(function(f){ return f.column; });
            var schemaMod = schemaAsColumnList(schemaEdge).filter(function(c){ return newCols.indexOf(c) === -1; }).concat(newCols);

            paramsCadData['schema-old'] = schemaEdge
            paramsCadData['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsCadData, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')

            $('#dialog-cadastral-data-'+ID).modal('hide')
        });
    },

    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }

         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },

    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },

     setName: function(name)
     {
         this.classLabel.setText(name);
         return this;
     },

     getPersistentAttributes :getPerAttr,

     setPersistentAttributes : function(memento)
     {
         this._super(memento);

         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }

});


//// MGRS ////

trans_MGRS = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_MGRS",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("MGRS"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

      var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        //adding dialog for choosing parameters of the transformer
        $('#canvas-parent').append('<div id="dialog-mgrs-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('MGRS'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<label form="attr" class="col-form-label">'+gettext('Select mode:')+'</label>'+
                            '<select class="form-control" id="select-mgrs'+ID+'">'+
                                '<option value="mgrstolatlon" selected>'+gettext('MGRS to geographic coordinates (EPSG - 4326):')+'</option>'+
                                '<option value="latlontomgrs">'+gettext('Geographic coordinates (EPSG - 4326) to MGRS:')+'</option>'+
                            '</select>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('MGRS grid attribute:')+'</label>'+
                                    '<select class="form-control" id="mgrs-'+ID+'"> </select>'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Longitude attribute:')+'</label>'+
                                    '<select class="form-control" id="lon-'+ID+'"> </select>'+
                                    '<label class="col-form-label">'+gettext('Latitude attribute:')+'</label>'+
                                    '<select class="form-control" id="lat-'+ID+'"> </select>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="mgrs-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        $('#mgrs-'+ID).attr('disabled', false)
        $('#lon-'+ID).attr('disabled', true)
        $('#lat-'+ID).attr('disabled', true)

        $('#select-mgrs'+ID).on('change', function() {
            
            if (this.value=='mgrstolatlon'){
                $('#mgrs-'+ID).attr('disabled', false)
                $('#lon-'+ID).attr('disabled', true)
                $('#lat-'+ID).attr('disabled', true)
            }
            if (this.value=='latlontomgrs'){
                $('#mgrs-'+ID).attr('disabled', true)
                $('#lon-'+ID).attr('disabled', false)
                $('#lat-'+ID).attr('disabled', false)
            }
        });
       

        icon.on("click", function(){

            setTimeout(function(){
                
                try{
                    // if it's not the first time opening parameters dialog
                    //json figure task will has already the schemas
                    //old is the schema that came from the edge
                    //the other one is result schema depending of parameters chosen
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                //get schema from the edge
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                //if edge schema and old schema is not the same is the first time you open parameters or
                //something was changed in the edge so we hace to create a new schema option
                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#mgrs-'+ID), schema, getStoredParamValue(ID, 'mgrs'))
                    refillSelectPreserving($('#lon-'+ID), schema, getStoredParamValue(ID, 'lon'))
                    refillSelectPreserving($('#lat-'+ID), schema, getStoredParamValue(ID, 'lat'))
                }

            },100);

            $('#dialog-mgrs-'+ID).modal('show')

        });

        $('#mgrs-accept-'+ID).click(function() {

            //parameters selected to json
            var paramsMGRS = {"id": ID,
                "parameters": [
                    {"select": $("#select-mgrs"+ID).val(),
                    "mgrs": $('#mgrs-'+ID).val(),
                    "lon": $('#lon-'+ID).val(),
                    "lat": $('#lat-'+ID).val()}
                ]
            };

            schemaMod =[...schemaEdge]
            
            if ($('#select-mgrs'+ID).val()=='mgrstolatlon'){
                schemaMod.push("_lon", "_lat")
            }else{
                schemaMod.push("_mgrs_grid")
            }
            
            //updating schema-old and schema parameters in json
            paramsMGRS['schema-old'] = schemaEdge
            paramsMGRS['schema'] = schemaMod

            //add the schema to a later edge if it exists
            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            
            //check if parameters are already in json canvas
            isAlreadyInCanvas(jsonParams, paramsMGRS, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            //set red color to another in order to know if parameters are checked
            icon.setColor('#4682B4')
            
            $('#dialog-mgrs-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});



//// Convert Text to Point ////

trans_TextToPoint = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_TextToPoint",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Text to Point"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

      var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        //adding dialog for choosing parameters of the transformer
        $('#canvas-parent').append('<div id="dialog-texttoepsg-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Text to Point'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+

                            '<div>'+
                                '<label class="col-form-label">'+gettext('Mode')+':</label>'+
                                '<div class="form-check">'+
                                    '<input type="radio" id="txt-to-point-'+ID+'" name="txt-to-point-'+ID+'" class="form-check-input" value="txt-to-point" checked="checked">'+
                                    '<label class="form-check-label">'+gettext('Text to Point')+'</label>'+
                                '</div>'+

                                '<div class="form-check">'+
                                    '<input type="radio" id="point-to-txt-'+ID+'" name="txt-to-point-'+ID+'" class="form-check-input" value="point-to-txt">'+
                                    '<label class="form-check-label">'+gettext('Point to text')+'</label>'+
                                '</div>'+
                            '</div>'+

                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Longitude attribute:')+' (X)</label>'+
                                    '<select class="form-control" id="lon-'+ID+'"> </select>'+
                                '</div>'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Latitude attribute:')+' (Y)</label>'+
                                    '<select class="form-control" id="lat-'+ID+'"> </select>'+
                                '</div>'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Insert EPSG:')+'</label>'+
                                    '<select id="epsg-'+ID+'" class="form-control">'+
                                        '<option value="">----</option>'+
                                    '</select>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="texttoepsg-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')


        $('input:radio[name="txt-to-point-'+ID+'" ]').change(function(){

            if ($(this).val() == 'txt-to-point'){
                
                $('#lon-'+ID).prop('disabled', false)
                $('#lat-'+ID).prop('disabled', false)
                $('#epsg-'+ID).prop('disabled', false)
                
                
            }
            else if ($(this).val() == 'point-to-txt'){
            
                $('#lon-'+ID).prop('disabled', true)
                $('#lat-'+ID).prop('disabled', true)
                $('#epsg-'+ID).prop('disabled', true)
            }
        });


        for(i=0;i<srs.length;i++){

            epsg = srs[i].code.split(":")[1]

            $('#epsg-'+ID).append(
                '<option value="'+epsg+'">'+srs[i].code+' - '+srs[i].title+'</option>'
            );
        }

        icon.on("click", function(){

            if ($('input:radio[name="txt-to-point-'+ID+'" ]:checked').val() == 'txt-to-point'){
                
                $('#lon-'+ID).prop('disabled', false)
                $('#lat-'+ID).prop('disabled', false)
                $('#epsg-'+ID).prop('disabled', false)
                
            }
            else if ($('input:radio[name="txt-to-point-'+ID+'" ]:checked').val() == 'point-to-txt'){
            
                $('#lon-'+ID).prop('disabled', true)
                $('#lat-'+ID).prop('disabled', true)
                $('#epsg-'+ID).prop('disabled', true)
            }


            setTimeout(function(){
                
                try{
                    // if it's not the first time opening parameters dialog
                    //json figure task will has already the schemas
                    //old is the schema that came from the edge
                    //the other one is result schema depending of parameters chosen
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                //get schema from the edge
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                //if edge schema and old schema is not the same is the first time you open parameters or
                //something was changed in the edge so we hace to create a new schema option
                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge

                    refillSelectPreserving($('#lon-'+ID), schema, getStoredParamValue(ID, 'lon'))
                    refillSelectPreserving($('#lat-'+ID), schema, getStoredParamValue(ID, 'lat'))
                }

            },100);

            $('#dialog-texttoepsg-'+ID).modal('show')

        });

        $('#texttoepsg-accept-'+ID).click(function() {

            //parameters selected to json
            var paramsTextToPoint = {"id": ID,
                "parameters": [
                    {"epsg": $('#epsg-'+ID).val(),
                    "lon": $('#lon-'+ID).val(),
                    "lat": $('#lat-'+ID).val(),
                    "txt-to-point": $('input:radio[name="txt-to-point-'+ID+'"]:checked').val()}
                ]
            };
            schemaMod =[...schemaEdge]

            console.log(paramsTextToPoint)
            
            if ($('input:radio[name="txt-to-point-'+ID+'" ]:checked').val() == 'point-to-txt'){
                schemaMod.push('_xlon')
                schemaMod.push('_ylat')

            }
            
            
            //updating schema-old and schema parameters in json
            paramsTextToPoint['schema-old'] = schemaEdge
            paramsTextToPoint['schema'] = schemaMod

            //add the schema to a later edge if it exists
            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            
            //check if parameters are already in json canvas
            isAlreadyInCanvas(jsonParams, paramsTextToPoint, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            //set red color to another in order to know if parameters are checked
            icon.setColor('#4682B4')
            
            $('#dialog-texttoepsg-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// WKT to GEOMetry ////

trans_WktGeom = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_WktGeom",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("WKT Geom."), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

      var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        //adding dialog for choosing parameters of the transformer
        $('#canvas-parent').append('<div id="dialog-wkt-geom-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('WKT to Geometry'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-8">'+
                                    '<label class="col-form-label">'+gettext('WKT string Attribute:')+'</label>'+
                                    '<select class="form-control" id="attr-'+ID+'"> </select>'+
                                '</div>'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Insert EPSG:')+'</label>'+
                                    '<select id="epsg-'+ID+'" class="form-control">'+
                                        '<option value="">----</option>'+
                                    '</select>'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="wkt-geom-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
        for(i=0;i<srs.length;i++){

            epsg = srs[i].code.split(":")[1]

            $('#epsg-'+ID).append(
                '<option value="'+epsg+'">'+srs[i].code+' - '+srs[i].title+'</option>'
            );
        }
        
        icon.on("click", function(){

            setTimeout(function(){
                
                try{
                    // if it's not the first time opening parameters dialog
                    //json figure task will has already the schemas
                    //old is the schema that came from the edge
                    //the other one is result schema depending of parameters chosen
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                //get schema from the edge
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                //if edge schema and old schema is not the same is the first time you open parameters or
                //something was changed in the edge so we hace to create a new schema option
                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                }

            },100);

            $('#dialog-wkt-geom-'+ID).modal('show')

        });

        $('#wkt-geom-accept-'+ID).click(function() {

            //parameters selected to json
            var paramsWktGeom = {"id": ID,
            "parameters": [
            {"attr": $('#attr-'+ID).val(),
            "epsg": $('#epsg-'+ID).val()}
            ]}

            schemaMod =[...schemaEdge]
            schemaMod.splice($('#attr-'+ID).prop('selectedIndex'), 1)

            //updating schema-old and schema parameters in json
            paramsWktGeom['schema-old'] = schemaEdge
            paramsWktGeom['schema'] = schemaMod

            //add the schema to a later edge if it exists
            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            
            //check if parameters are already in json canvas
            isAlreadyInCanvas(jsonParams, paramsWktGeom, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            //set red color to another in order to know if parameters are checked
            icon.setColor('#4682B4')
            
            $('#dialog-wkt-geom-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// Split Attribute////

trans_SplitAttr = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_SplitAttr",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Split Attribute"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

      var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        //adding dialog for choosing parameters of the transformer
        $('#canvas-parent').append('<div id="dialog-split-attr-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Split Attribute'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('String Attribute:')+'</label>'+
                                    '<select class="form-control" id="attr-'+ID+'"> </select>'+
                                '</div>'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('List Name:')+'</label>'+
                                    '<input id="list-'+ID+'" type="text" value="_list" size="40" class="form-control" pattern="[A-Za-z]{3}">'+
                                '</div>'+
                                '<div class="col-md-4">'+
                                    '<label class="col-form-label">'+gettext('Split by:')+'</label>'+
                                    '<input id="split-'+ID+'" type="text" value="" size="40" class="form-control" pattern="[A-Za-z]{3}">'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="split-attr-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
        
        icon.on("click", function(){

            setTimeout(function(){
                
                try{
                    // if it's not the first time opening parameters dialog
                    //json figure task will has already the schemas
                    //old is the schema that came from the edge
                    //the other one is result schema depending of parameters chosen
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                //get schema from the edge
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                //if edge schema and old schema is not the same is the first time you open parameters or
                //something was changed in the edge so we hace to create a new schema option
                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                }

            },100);

            $('#dialog-split-attr-'+ID).modal('show')

        });

        $('#split-attr-accept-'+ID).click(function() {

            //parameters selected to json
            var paramsSplitAttr = {"id": ID,
            "parameters": [
            {"attr": $('#attr-'+ID).val(),
            "list": $('#list-'+ID).val(),
            "split": $('#split-'+ID).val()}
            ]}

            schemaMod =[...schemaEdge]
            schemaMod.splice($('#attr-'+ID).prop('selectedIndex'), 1)
            schemaMod.push($('#list-'+ID).val())

            //updating schema-old and schema parameters in json
            paramsSplitAttr['schema-old'] = schemaEdge
            paramsSplitAttr['schema'] = schemaMod


            //add the schema to a later edge if it exists
            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            
            //check if parameters are already in json canvas
            isAlreadyInCanvas(jsonParams, paramsSplitAttr, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            //set red color to another in order to know if parameters are checked
            icon.setColor('#4682B4')
            
            $('#dialog-split-attr-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// Explode List////

trans_ExplodeList = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_ExplodeList",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Explode List"),
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

      var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        //adding dialog for choosing parameters of the transformer
        $('#canvas-parent').append('<div id="dialog-explode-list-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Explode List'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div class="row" style="margin-top:8px">'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('List Name:')+'</label>'+
                                    '<select class="form-control" id="list-'+ID+'"> </select>'+
                                '</div>'+
                                '<div class="col-md-6">'+
                                    '<label class="col-form-label">'+gettext('Attribute Name:')+'</label>'+
                                    '<input id="attr-'+ID+'" type="text" value="_attr" size="40" class="form-control" pattern="[A-Za-z]{3}">'+
                                '</div>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="explode-list-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
        
        icon.on("click", function(){

            setTimeout(function(){
                
                try{
                    // if it's not the first time opening parameters dialog
                    //json figure task will has already the schemas
                    //old is the schema that came from the edge
                    //the other one is result schema depending of parameters chosen
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                //get schema from the edge
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                //if edge schema and old schema is not the same is the first time you open parameters or
                //something was changed in the edge so we hace to create a new schema option
                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#list-'+ID), schema, getStoredParamValue(ID, 'list'))
                }

            },100);

            $('#dialog-explode-list-'+ID).modal('show')

        });

        $('#explode-list-accept-'+ID).click(function() {

            //parameters selected to json
            var paramsSplitAttr = {"id": ID,
            "parameters": [
            {"attr": $('#attr-'+ID).val(),
            "list": $('#list-'+ID).val()}
            ]}

            schemaMod =[...schemaEdge]
            schemaMod.splice($('#list-'+ID).prop('selectedIndex'), 1)
            schemaMod.push($('#attr-'+ID).val())

            //updating schema-old and schema parameters in json
            paramsSplitAttr['schema-old'] = schemaEdge
            paramsSplitAttr['schema'] = schemaMod

            //add the schema to a later edge if it exists
            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            
            //check if parameters are already in json canvas
            isAlreadyInCanvas(jsonParams, paramsSplitAttr, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            //set red color to another in order to know if parameters are checked
            icon.setColor('#4682B4')
            
            $('#dialog-explode-list-'+ID).modal('hide')

        });

    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id, [input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// UNION ////

trans_Union = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Union",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Union"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-union-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Union'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Group by:')+'</label>'+
                                '<select class="form-control" id="group-by-attr-'+ID+'"> </select>'+
                            '</div>'+
                            '<div>'+
                                '<input type="checkbox" name="multi" id="multi-'+ID+'" value="" />'+
                                '<label for="checkbox">'+gettext('Multigeometry for all features of the output')+'</label>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="union-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)
                schemaEdge = ['-'].concat(schemaEdge)
                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                    refillSelectPreserving($('#group-by-attr-'+ID), schema, getStoredParamValue(ID, 'group-by-attr'))
                }

            },100);
            

            $('#dialog-union-'+ID).modal('show')

        });

        $('#union-accept-'+ID).click(function() {

            if($("#multi-"+ID).is(':checked')){
                $("#multi-"+ID).val("true")
                
            }else{
                $("#multi-"+ID).val("")
            };

            var paramsUnion = {"id": ID,
            "parameters": [
                {"group-by-attr": $('#group-by-attr-'+ID).val(),
                "multi": $('#multi-'+ID).val()}
            ]}


            if($('#group-by-attr-'+ID).val()=== "-"){
                schemaMod =[...schemaEdge]
                schemaMod.shift();
            }else{
                schemaMod=[$('#group-by-attr-'+ID).val()]
            }
            
            paramsUnion['schema'] = schemaMod
            paramsUnion['schema-old'] = schemaEdge

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsUnion, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-union-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// GEOMETRY FILTER ////

trans_RemoveGeom = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_RemoveGeom",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext('Remove Geom.'), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)
        
      var context = this

        icon.on("click", function(){

            schema = passSchemaWhenInputTask(context.canvas, listLabel, ID)

            var paramsRGeom = {"id": ID}

            paramsRGeom['schema-old'] = schema

            schemaMod = [...schema]

            paramsRGeom['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsRGeom, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
                
        })
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext('Input'),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext('Output'),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var input1 = label1.createPort("input");
        input1.setName("input_"+label1.id);

        var output = label2.createPort("output");
        output.setName("output_"+label2.id);


	    if($.isNumeric(optionalIndex)){
            this.add(label1, null, optionalIndex+1);
            this.add(label2, null, optionalIndex+1);
	    }
	    else{
            this.add(label1);
            this.add(label2);

        }
         
        listLabel.push([this.id, [input1.name], [output.name]])

	    return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// GEOMETRY FILTER ////

trans_FilterGeom = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_FilterGeom",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext('Filter Geom.'), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({ 
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)
        
      var context = this

        icon.on("click", function(){
            schema = passSchemaWhenInputTask(context.canvas, listLabel, ID)

            var paramsFGeom = {"id": ID}

            paramsFGeom['schema-old'] = schema

            if (Array.isArray(schema[0])){
                schemaMod = [schema[0], schema[0], schema[0], schema[0], schema[0], schema[0]]
            }
            else{
                schemaMod = [...schema]
            }

            paramsFGeom['schema'] = schemaMod

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)

            isAlreadyInCanvas(jsonParams, paramsFGeom, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
                
        })
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext('Input'),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext('Points'),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label3 =new draw2d.shape.basic.Label({
            text: gettext('Multipoints'),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label4 =new draw2d.shape.basic.Label({
            text: gettext("Lines"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label5 =new draw2d.shape.basic.Label({
            text: gettext("Multilines"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label6 =new draw2d.shape.basic.Label({
            text: gettext("Polygons"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var label7 =new draw2d.shape.basic.Label({
            text: gettext("Multipolygons"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

        var input1 = label1.createPort("input");
        input1.setName("input_"+label1.id);

        var output = label2.createPort("output");
        output.setName("output_"+label2.id);

	    var output1= label3.createPort("output");
        output1.setName("output_"+label3.id);

	    var output2= label4.createPort("output");
        output2.setName("output_"+label4.id);

	    var output3= label5.createPort("output");
        output3.setName("output_"+label5.id);
    
        var output4= label6.createPort("output");
        output4.setName("output_"+label6.id);

        var output5= label7.createPort("output");
        output5.setName("output_"+label7.id);

	    if($.isNumeric(optionalIndex)){
            this.add(label1, null, optionalIndex+1);
            this.add(label2, null, optionalIndex+1);
            this.add(label3, null, optionalIndex+1);
            this.add(label4, null, optionalIndex+1);
            this.add(label5, null, optionalIndex+1);
            this.add(label6, null, optionalIndex+1);
            this.add(label7, null, optionalIndex+1);
	    }
	    else{
            this.add(label1);
            this.add(label2);
            this.add(label3);
            this.add(label4);
            this.add(label5);
            this.add(label6);
            this.add(label7);
        }
         
        listLabel.push([this.id, [input1.name], [output.name, output1.name, output2.name, output3.name, output4.name, output5.name]])

	    return label1, label2, label3, label4, label5, label6;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});


//// EXPLODE GEOMETRY ////

trans_ExplodeGeom = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_ExplodeGeom",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Explode Geometry"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)


                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                }

            },100);
            
            var paramsExplodGeom = {"id": ID}
            
            paramsExplodGeom['schema'] = schemaEdge
            paramsExplodGeom['schema-old'] = schemaEdge

            passSchemaToEdgeConnected(ID, listLabel, schemaEdge, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsExplodGeom, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')

        })
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// LINE ENDPOINTS ////

trans_LineEndPoints = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_LineEndPoints",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Line EndPoints"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){

                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)


                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                }

                var paramsLineEndpoints = {"id": ID}

                schemaMod =[...schemaEdge]
                schemaMod.push('_xini')
                schemaMod.push('_yini')
                schemaMod.push('_xend')
                schemaMod.push('_yend')
                
                paramsLineEndpoints['schema'] = schemaMod
                paramsLineEndpoints['schema-old'] = schemaEdge
    
                passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
                isAlreadyInCanvas(jsonParams, paramsLineEndpoints, ID)
                if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
    
                icon.setColor('#4682B4')

            },100);
            
        })
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});


//// CALCULATE LENGTH ////

trans_CalcLength = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_CalcLength",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Calculate length"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){

                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)


                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                }

                var paramsLineEndpoints = {"id": ID}

                schemaMod =[...schemaEdge]
                schemaMod.push('_length')
                
                paramsLineEndpoints['schema'] = schemaMod
                paramsLineEndpoints['schema-old'] = schemaEdge
    
                passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
                isAlreadyInCanvas(jsonParams, paramsLineEndpoints, ID)
                if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }
    
                icon.setColor('#4682B4')

            },100);
            
        })
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});


//// CALCULATE AREA ////

trans_CalcArea = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_CalcArea",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Calculate Area"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-calc-area-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Calculate Area'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('New area attribute:')+'</label>'+
                                '<input id="attr-'+ID+'" type="text" size="40" value="_area" class="form-control" pattern="[A-Za-z]{3}">'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="calc-area--accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]

                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                }

            },100);
            
            $('#dialog-calc-area-'+ID).modal('show')

        });

        $('#calc-area--accept-'+ID).click(function() {

            var paramsCalcArea = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val()}
            ]}

            schemaMod =[...schemaEdge]
            schemaMod.push($('#attr-'+ID).val())
            
            paramsCalcArea['schema'] = schemaMod
            paramsCalcArea['schema-old'] = schemaEdge
            
            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsCalcArea, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-calc-area-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// CURRENT DATE ////

trans_CurrentDate = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_CurrentDate",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Current Date"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-current-date-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Current Date'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('New date attribute')+':</label>'+
                                '<input id="attr-'+ID+'" type="text" size="40" value="_date" class="form-control" pattern="[A-Za-z]{3}">'+
                                '<input type="checkbox" name="checkbox" id="checkbox-'+ID+'" value=""/>'+
                                '<label for="checkbox">'+gettext('Time Stamp')+'</label>'+
                            
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="current-date-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
      var context = this

    $("#checkbox-"+ID).click(function() {
        if($("#checkbox-"+ID).is(':checked')){
            $('#checkbox-'+ID).val("true")
        }else{
            $('#checkbox-'+ID).val("")
        }

    });

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge
                }

            },100);
            

            $('#dialog-current-date-'+ID).modal('show')

        });

        $('#current-date-accept-'+ID).click(function() {

            var paramsDate = {"id": ID,
            "parameters": [
                {"attr": $('#attr-'+ID).val(),
                "checkbox": $('#checkbox-'+ID).val(),
                "format": $('#format-'+ID).val()}
            ]}

            schemaMod =[...schemaEdge]
            
            schemaMod.push($('#attr-'+ID).val())
            
            paramsDate['schema'] = schemaMod
            paramsDate['schema-old'] = schemaEdge

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsDate, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-current-date-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        
        this.remove(this.children.get(index+1).figure);
        
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// GEOCODER////

trans_Geocoder = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Geocoder",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Geocoder"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-geocoder-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Geocoder'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Engine')+'</label>'+
                                '<select class="form-control" id="engine-option-'+ID+'">'+
                                    '<option value="ICV"> Geocodificador ICV - EPSG:25830</option>'+
                                '</select>'+    
                            '</div>'+

                            '<div>'+
                                '<label class="col-form-label">'+gettext('Mode')+'</label>'+
                                '<select class="form-control" id="mode-option-'+ID+'">'+
                                    '<option value="direct" selected = "selected"> '+gettext('Direct')+'</option>'+
                                    '<option value="reverse"> '+gettext('Reverse')+'</option>'+
                                '</select>'+    
                            '</div>'+

                            '<div id = "direct-'+ID+'">'+

                                '<div class="row" style="margin-top:8px">'+
                                    '<div class="col-md-8">'+
                                        '<label class="col-form-label">'+gettext('Attribute:')+'</label>'+
                                        '<select class="form-control" id="attr-'+ID+'"> </select>'+
                                    '</div>'+
                                    '<div class="col-md-4">'+
                                        '<label class="col-form-label">&nbsp;</label>'+
                                        '<div style="text-align:right">'+
                                            '<button type="button" class="btn btn-default btn-sm" id="add-'+ID+'"><i class="fa fa-plus" aria-hidden="true"></i></button>'+
                                            '<button type="button" class="btn btn-default btn-sm" id="quit-'+ID+'"><i class="fa fa-minus" aria-hidden="true"></i></button>'+
                                        '</div>'+
                                    '</div>'+
                                '</div>'+

                                '<div>'+
                                    '<label form="" class="col-form-label">'+gettext('Attributes selected:')+'</label>'+
                                    '<input id="attr-selected-'+ID+'" type="text" size="40" value="" class="form-control" pattern="[A-Za-z]{3}" disabled>'+
                                '</div>'+
                            '</div>'+

                            '<div id = "reverse-'+ID+'">'+

                                '<div>'+
                                    '<label form="attr" class="col-form-label">'+gettext('Longitude attribute:')+' (X) </label>'+
                                    '<select class="form-control" id="x-'+ID+'"> </select>'+
                                '</div>'+
                                '<div>'+
                                    '<label form="attr" class="col-form-label">'+gettext('Latitude attribute:')+' (Y) </label>'+
                                    '<select class="form-control" id="y-'+ID+'"> </select>'+
                                '</div>'+
                            '</div>'+

                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="geocoder-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        for (i = 0; i < providers.length; i++){
                        
            if(providers[i].type.includes('cartociudad')){
                $('#engine-option-'+ID).append('<option value="'+providers[i].type+'"> '+providers[i].name+' - EPSG:4258</option>')
            }else{
                $('#engine-option-'+ID).append('<option value="'+providers[i].type+'"> '+providers[i].name+' - EPSG:4326</option>')

            }
        }

        $("#reverse-"+ID).slideUp("slow");

        var context = this

        $("#mode-option-"+ID).change(function() {
            if($("#mode-option-"+ID).val() == 'direct'){

                $("#direct-"+ID).slideDown("slow");
                $("#reverse-"+ID).slideUp("slow");

            }else if($("#mode-option-"+ID).val() == 'reverse'){

                $("#direct-"+ID).slideUp("slow");
                $("#reverse-"+ID).slideDown("slow");

            }
        });

        var input = $("#attr-selected-"+ID)

        $( "#add-"+ID ).click(function() {

            if (input.val() == ''){
                input.val($("#attr-"+ID).val())
            }else{
                input.val(input.val() +' '+ $("#attr-"+ID).val())
            }

        });

        $( "#quit-"+ID ).click(function() {
            
            attr = $("#attr-selected-"+ID).val().split(" ")
            attr.pop()
            attr = attr.join(" ")

            $("#attr-selected-"+ID).val(attr)

          });

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge

                    refillSelectPreserving($('#attr-'+ID), schema, getStoredParamValue(ID, 'attr'))
                    refillSelectPreserving($('#x-'+ID), schema, getStoredParamValue(ID, 'x'))
                    refillSelectPreserving($('#y-'+ID), schema, getStoredParamValue(ID, 'y'))
                }

            },100);

            if($("#mode-option-"+ID).val() == 'direct'){

                $("#direct-"+ID).slideDown("slow");
                $("#reverse-"+ID).slideUp("slow");

            }else if($("#mode-option-"+ID).val() == 'reverse'){

                $("#direct-"+ID).slideUp("slow");
                $("#reverse-"+ID).slideDown("slow");
            }
            
            $('#dialog-geocoder-'+ID).modal('show')

        });

        $('#geocoder-accept-'+ID).click(function() {

            var paramsGeocoder = {"id": ID,
            "parameters": [
                {
                "engine-option": $('#engine-option-'+ID).val(),
                "mode-option": $('#mode-option-'+ID).val(),
                "attr": $('#attr-'+ID).val(),
                "attr-selected": $('#attr-selected-'+ID).val(),
                "x": $('#x-'+ID).val(),
                "y": $('#y-'+ID).val()
                }
            ]};

            schemaMod =[...schemaEdge]

            if($("#mode-option-"+ID).val() == 'direct'){
                schemaMod.push('_X')
                schemaMod.push('_Y')
            }else{
                schemaMod.push('_ADDRESS')
            }
            
            paramsGeocoder['schema'] = schemaMod
            paramsGeocoder['schema-old'] = schemaEdge

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsGeocoder, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-geocoder-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        
        this.remove(this.children.get(index+1).figure);
        
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

//// BUFFER ////

trans_Buffer = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "trans_Buffer",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
      
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Buffer"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-buffer-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Buffer'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<div>'+
                                '<label class="col-form-label">'+gettext('Mode')+'</label>'+
                                '<select class="form-control" id="mode-option-'+ID+'">'+
                                    '<option value="radius" selected = "selected"> '+gettext('Insert radius value')+'</option>'+
                                    '<option value="reach-area"> '+gettext('Make buffer to reach an area')+'</option>'+
                                '</select>'+    
                            '</div>'+

                            '<br>'+

                            '<div id = "radius-'+ID+'">'+

                                '<div>'+

                                    '<label class="col-form-label">'+gettext('Radius')+'</label>'+
                                    '<div class="form-check">'+
                                        '<input type="radio" id="value-'+ID+'" name="radio-radius-'+ID+'" class="form-check-input" value="value" checked="checked">'+
                                        '<label for="value-'+ID+' class="form-check-label">'+gettext('Insert radius value')+'</label>'+
                                    '</div>'+

                                    '<div class="form-check">'+
                                        '<input type="radio" id="attr-'+ID+'" name="radio-radius-'+ID+'" class="form-check-input" value="attr">'+
                                        '<label for="attr-'+ID+'" class="form-check-label">'+gettext('Select attribute with the radius value')+'</label>'+
                                    '</div>'+
                                '</div>'+

                                '<div>'+
                                    '<label form="" class="col-form-label">'+gettext('Radius value')+'</label>'+
                                    '<input id="radius-value-'+ID+'" type="text" size="40" value="" class="form-control" pattern="[A-Za-z]{3}" >'+
                                '</div>'+

                                '<div>'+
                                    '<label form="attr" class="col-form-label">'+gettext('Radius attribute')+':</label>'+
                                    '<select class="form-control" id="radius-attr-'+ID+'" disabled> </select>'+
                                '</div>'+


                            '</div>'+

                            '<div id = "reach-area-'+ID+'">'+

                                /*'<div>'+
                                    '<label form="attr" class="col-form-label">'+gettext('Current Area Attribute')+' </label>'+
                                    '<select class="form-control" id="current-area-attr-'+ID+'"> </select>'+
                                '</div>'+*/
                                '<div>'+
                                    '<label form="attr" class="col-form-label">'+gettext('Area attribute to reach')+' </label>'+
                                    '<select class="form-control" id="area-attr-reach-'+ID+'"> </select>'+
                                '</div>'+

                                '<div>'+
                                    '<label form="attr" class="col-form-label">'+gettext('Radius increase')+' </label>'+
                                    '<input id="radius-increase-'+ID+'" type="number" value="0.001" min="0" step="0.001" class="form-control" >'+
                                '</div>'+

                            '</div>'+

                            '<br>'+

                            '<div id = "style-params-'+ID+'">'+

                                '<label class="col-form-label">'+gettext('Buffer style parameters')+'</label>'+
                                '<br>'+

                                '<div class="row" style="margin-top:8px">'+
                                    '<div class="col-md-6">'+
                                        '<label class="col-form-label">'+gettext('Quadrant segments')+'</label>'+
                                        '<input id="quad-segs-'+ID+'" type="number" value="8" class="form-control">'+
                                    '</div>'+
                                    '<div class="col-md-6">'+
                                        '<label class="col-form-label">'+gettext('End cap style')+'</label>'+
                                        '<select class="form-control" id="end-cap-option-'+ID+'">'+
                                            '<option value="round">'+gettext('Round')+'</option>'+
                                            '<option value="flat">'+gettext('Flat')+'</option>'+
                                            '<option value="square">'+gettext('Square')+'</option>'+
                                        '</select>'+
                                    '</div>'+
                                '</div>'+
                                '<div class="row" style="margin-top:8px">'+
                                    '<div class="col-md-6">'+
                                        '<label class="col-form-label">'+gettext('Join style')+'</label>'+
                                        '<select class="form-control" id="join-option-'+ID+'">'+
                                            '<option value="round">'+gettext('Round')+'</option>'+
                                            '<option value="mitre">'+gettext('Mitre')+'</option>'+
                                            '<option value="bevel">'+gettext('Bevel')+'</option>'+
                                        '</select>'+
                                    '</div>'+
                                    '<div class="col-md-6">'+
                                        '<label class="col-form-label">'+gettext('Mitre limit')+'</label>'+
                                        '<input id="mitre-limit-'+ID+'" type="number" value="5.0" step="0.1" class="form-control">'+
                                    '</div>'+
                                '</div>'+

                                '<div>'+
                                    '<label form="attr" class="col-form-label">'+gettext('Side')+' </label>'+
                                    '<select class="form-control" id="side-option-'+ID+'">'+
                                        '<option value="both">'+gettext('Both')+'</option>'+
                                        '<option value="left">'+gettext('Left')+'</option>'+
                                        '<option value="right">'+gettext('Right')+'</option>'+
                                    '</select>'+
                                '</div>'+

                            '</div>'+

                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="buffer-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        $("#reach-area-"+ID).slideUp("slow");

        var context = this

        $("#mode-option-"+ID).change(function() {
            if($("#mode-option-"+ID).val() == 'radius'){

                $("#radius-"+ID).slideDown("slow");
                $("#reach-area-"+ID).slideUp("slow");

            }else if($("#mode-option-"+ID).val() == 'reach-area'){

                $("#radius-"+ID).slideUp("slow");
                $("#reach-area-"+ID).slideDown("slow");

            }
        });

        $('input:radio[name="radio-radius-'+ID+'"]').change(function(){

            if ($(this).val() == 'value'){
                
                $('#radius-value-'+ID).prop('disabled', false)
                $('#radius-attr-'+ID).prop('disabled', true)
                
            }
            else if ($(this).val() == 'attr'){
            
                $('#radius-value-'+ID).prop('disabled', true)
                $('#radius-attr-'+ID).prop('disabled', false)
            }
        });

        icon.on("click", function(){

            if ($('input:radio[name="radio-radius-'+ID+'"]:checked').val() == 'value'){
                
                $('#radius-value-'+ID).prop('disabled', false)
                $('#radius-attr-'+ID).prop('disabled', true)
                
            }
            else if ($('input:radio[name="radio-radius-'+ID+'"]:checked').val() == 'attr'){
            
                $('#radius-value-'+ID).prop('disabled', true)
                $('#radius-attr-'+ID).prop('disabled', false)
            }

            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge

                    refillSelectPreserving($('#radius-attr-'+ID), schema, getStoredParamValue(ID, 'radius-attr'))
                    refillSelectPreserving($('#area-attr-reach-'+ID), schema, getStoredParamValue(ID, 'area-attr-reach'))
                }

            },100);

            if($("#mode-option-"+ID).val() == 'radius'){
    
                $("#radius-"+ID).slideDown("slow");
                $("#reach-area-"+ID).slideUp("slow");

            }else if($("#mode-option-"+ID).val() == 'reach-area'){

                $("#radius-"+ID).slideUp("slow");
                $("#reach-area-"+ID).slideDown("slow");

            }
            
            $('#dialog-buffer-'+ID).modal('show')

        });

        $('#buffer-accept-'+ID).click(function() {

            var paramsBuffer = {"id": ID,
            "parameters": [
                {
                "mode-option": $('#mode-option-'+ID).val(),
                "radio-radius": $('input:radio[name="radio-radius-'+ID+'"]:checked').val(),
                "radius-value": $('#radius-value-'+ID).val(),
                "radius-attr": $('#radius-attr-'+ID).val(),
                //"current-area-attr": $('#current-area-attr-'+ID).val(),
                "area-attr-reach": $('#area-attr-reach-'+ID).val(),
                "quad-segs": $('#quad-segs-'+ID).val(),
                "end-cap-option": $('#end-cap-option-'+ID).val(),
                "join-option": $('#join-option-'+ID).val(),
                "mitre-limit": $('#mitre-limit-'+ID).val(),
                "side-option": $('#side-option-'+ID).val(),
                "radius-increase": $('#radius-increase-'+ID).val(),
                "schema": schemaEdge
                }
            ]};

            schemaMod =[...schemaEdge]
            
            paramsBuffer['schema'] = schemaMod
            paramsBuffer['schema-old'] = schemaEdge

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsBuffer, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-buffer-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function( optionalIndex)
    {
	   	 var label1 =new draw2d.shape.basic.Label({
	   	     text: gettext("Input"),
	   	     stroke:0.2,
	   	     radius:0,
	   	     bgColor:"#ffffff",
	   	     padding:{left:10, top:3, right:10, bottom:5},
	   	     fontColor:"#111111",
             resizeable:true
	   	 });

	   	 var label2 =new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke:0.2,
            radius:0,
            bgColor:"#ffffff",
            padding:{left:40, top:3, right:10, bottom:5},
            fontColor:"#111111",
            resizeable:true
        });

         var input = label1.createPort("input");
         input.setName("input_"+label1.id);

	     var output= label2.createPort("output");
         output.setName("output_"+label2.id);

	     if($.isNumeric(optionalIndex)){
             this.add(label1, null, optionalIndex+1);
             this.add(label2, null, optionalIndex+1);
	     }
	     else{
             this.add(label1);
             this.add(label2);
         }
         
         listLabel.push([this.id,[input.name], [output.name]])

	     return label1, label2;
    },
        /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        
        this.remove(this.children.get(index+1).figure);
        
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     

     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes :getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

         return this;
     }  

});

////////////////////////////////////////////////  SALIDAS /////////////////////////////////////////////////////////

//// OUTPUT POSTGIS ////

output_Postgis = draw2d.shape.layout.VerticalLayout.extend({

	NAME: "output_Postgis",
	
    init : function(attr)
    {
    	this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text:"PgSQL/PostGIS", 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor: (ETL_NODE_STYLE.output && ETL_NODE_STYLE.output.header) || "#e8832a", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        // Etiqueta sin los dos puntos finales (se reutilizan los textos traducidos de siempre)
        var noColon = function(text){ return String(text).replace(/\s*:\s*$/, ''); };
        var pgOutChoice = function(value, idPrefix, text, title){
            return '<label class="etl-choice" for="'+idPrefix+'-'+ID+'"'+(title ? ' title="'+title+'"' : '')+'>'+
                       '<input type="radio" id="'+idPrefix+'-'+ID+'" name="operation-'+ID+'" value="'+value+'"'+(value === 'CREATE' ? ' checked="checked"' : '')+'>'+
                       '<span>'+text+'</span>'+
                   '</label>';
        };

        $('#canvas-parent').append('<div id="dialog-output-postgis-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog etl-pgout" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="'+gettext('Close')+'">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title">'+paramsTransTpl.replace('{}', gettext('PostGIS'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            // Destino: conexión, esquema y tabla (los dos últimos se cargan con ↻ o se escriben)
                            '<section class="etl-form-section">'+
                                '<h5 class="etl-form-section__title">'+gettext('Destination')+'</h5>'+
                                '<div class="etl-form-field">'+
                                    '<label for="db-option-'+ID+'">'+noColon(gettext('DB Connection:'))+'</label>'+
                                    '<select id="db-option-'+ID+'" class="form-control"></select>'+
                                '</div>'+
                                '<div class="etl-form-field">'+
                                    '<label for="schema-name-option-'+ID+'">'+noColon(gettext('Schema:'))+'</label>'+
                                    '<div class="etl-form-inline">'+
                                        '<div class="etl-form-inline__grow"><select id="schema-name-option-'+ID+'" class="form-control"></select></div>'+
                                        '<a href="#" id="get-schemas-'+ID+'" class="etl-icon-btn" role="button" title="'+gettext('Get schemas')+'" aria-label="'+gettext('Get schemas')+'"><i class="fa fa-refresh" aria-hidden="true"></i></a>'+
                                    '</div>'+
                                '</div>'+
                                '<div class="etl-form-field">'+
                                    '<label for="tablename-'+ID+'">'+noColon(gettext('Table name:'))+'</label>'+
                                    '<div class="etl-form-inline">'+
                                        '<div class="etl-form-inline__grow"><select id="tablename-'+ID+'" class="form-control"></select></div>'+
                                        '<a href="#" id="get-tables-out-'+ID+'" class="etl-icon-btn" role="button" title="'+gettext('Get tables')+'" aria-label="'+gettext('Get tables')+'"><i class="fa fa-refresh" aria-hidden="true"></i></a>'+
                                    '</div>'+
                                '</div>'+
                            '</section>'+

                            '<section class="etl-form-section">'+
                                '<h5 class="etl-form-section__title">'+gettext('Operation')+'</h5>'+
                                '<div class="etl-choice-grid" role="radiogroup" aria-label="'+gettext('Operation')+'">'+
                                    pgOutChoice('CREATE', 'create', gettext('Create'))+
                                    pgOutChoice('OVERWRITE', 'overwrite', gettext('Overwrite'))+
                                    pgOutChoice('DROPANDCREATE', 'dropandcreate', gettext('Drop and create'))+
                                    pgOutChoice('APPEND', 'append', gettext('Append'))+
                                    pgOutChoice('UPDATE', 'update', gettext('Update'))+
                                    // Actualizar o insertar: actualiza por la columna de cruce y añade las filas nuevas
                                    pgOutChoice('UPSERT', 'upsert', gettext('Update or insert'), gettext('Updates the rows that already exist (by the match column) and inserts the new ones'))+
                                    pgOutChoice('DELETE', 'delete', gettext('Delete'))+
                                '</div>'+
                            '</section>'+

                            // Opciones: solo se ve el bloque de la operación elegida (syncPgOutSections)
                            '<section class="etl-form-section" id="pgout-options-'+ID+'">'+
                                '<h5 class="etl-form-section__title">'+gettext('Options')+'</h5>'+
                                '<div class="etl-form-field" id="pgout-match-'+ID+'">'+
                                    '<label for="match-'+ID+'">'+noColon(gettext('Match column:'))+'</label>'+
                                    '<select class="form-control" id="match-'+ID+'" disabled> </select>'+
                                    '<p class="etl-form-help">'+gettext('Column that identifies each row in the target table.')+'</p>'+
                                '</div>'+
                                // Opciones de APPEND (opcionales; sin marcar, APPEND hace lo de siempre)
                                '<div id="append-options-'+ID+'">'+
                                    '<label class="etl-check" for="preserve-fid-'+ID+'">'+
                                        '<input type="checkbox" id="preserve-fid-'+ID+'" disabled>'+
                                        '<span>'+gettext('Preserve FID')+'</span>'+
                                    '</label>'+
                                    '<label class="etl-check" for="renumber-'+ID+'" title="'+gettext('Does not copy ogc_fid: the target table numbers the new rows. Needed to append to the same table again and again.')+'">'+
                                        '<input type="checkbox" id="renumber-'+ID+'" disabled>'+
                                        '<span>'+gettext('Number the rows in the target table')+'</span>'+
                                    '</label>'+
                                    '<div class="etl-form-sentence">'+
                                        '<label for="retention-days-'+ID+'">'+gettext('Keep only the last')+'</label>'+
                                        '<input type="number" min="1" step="1" id="retention-days-'+ID+'" class="form-control etl-form-sentence__num" disabled>'+
                                        '<label for="retention-field-'+ID+'">'+gettext('days, by the date field')+'</label>'+
                                        '<select id="retention-field-'+ID+'" class="form-control etl-form-sentence__select" disabled></select>'+
                                    '</div>'+
                                    '<p class="etl-form-help">'+gettext('Leave the days empty to keep all the rows.')+'</p>'+
                                '</div>'+
                                '<div id="gvsigol-fields-container-'+ID+'">'+
                                    '<label class="etl-check" for="create-gvsigol-fields-'+ID+'" title="'+gettext('Auto-create gvSIG Online fields')+'">'+
                                        '<input type="checkbox" id="create-gvsigol-fields-'+ID+'" checked>'+
                                        '<span>'+gettext('Create feat_date_gvol and feat_version_gvol fields')+'</span>'+
                                    '</label>'+
                                '</div>'+
                            '</section>'+

                            '<div class="etl-form-field etl-form-field--row">'+
                                '<label for="order-'+ID+'">'+gettext('Order')+'</label>'+
                                '<input type="number" id="order-'+ID+'" value="0" class="form-control etl-form-sentence__num">'+
                                '<span class="etl-form-help">'+gettext('Outputs with a lower number are written first.')+'</span>'+
                            '</div>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="output-postgis-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')

        for(i=0;i<dbc.length;i++){

            if(dbc[i].type == 'PostgreSQL' || dbc[i].type == 'PostGIS'){
                $('#db-option-'+ID).append(
                    '<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>'
                );
            }
        };

        $('input:radio[name="operation-'+ID+'"]').change(function(){
            
            if ($(this).val()=='UPDATE' || $(this).val()=='UPSERT' || $(this).val()=='DELETE'){
                $('#match-'+ID).attr('disabled', false)
            }
            else{
                $('#match-'+ID).attr('disabled', true)
            }
            
            // Mostrar/ocultar checkbox de campos gvSIG Online según la operación
            if ($(this).val()=='CREATE' || $(this).val()=='DROPANDCREATE'){
                $('#gvsigol-fields-container-'+ID).show()
            }
            else{
                $('#gvsigol-fields-container-'+ID).hide()
            }
        });

        $('input[name="operation-'+ID+'"]').change(function() {
            if ($(this).val() === 'APPEND') {
                $('#preserve-fid-'+ID).prop('disabled', false).prop('checked', false);
            } else {
                $('#preserve-fid-'+ID).prop('disabled', true).prop('checked', false);
            }
        });

        // Opciones de APPEND: activas solo con APPEND; «Numerar» y «Preserve FID» se excluyen
        var syncAppendOptions = function(){
            var isAppend = $('input:radio[name="operation-'+ID+'"]:checked').val() === 'APPEND';
            $('#renumber-'+ID+', #retention-days-'+ID+', #retention-field-'+ID).prop('disabled', !isAppend);
            if (!isAppend){
                $('#renumber-'+ID).prop('checked', false);
                $('#retention-days-'+ID).val('');
            }
            if ($('#renumber-'+ID).is(':checked')){
                $('#preserve-fid-'+ID).prop('checked', false).prop('disabled', true);
            } else if (isAppend){
                $('#preserve-fid-'+ID).prop('disabled', false);
            }
        };
        $('input[name="operation-'+ID+'"]').change(syncAppendOptions);
        $('#renumber-'+ID).change(syncAppendOptions);

        // Solo se ve el bloque de opciones de la operación elegida; sin ninguno, se oculta la sección
        var syncPgOutSections = function(){
            var op = $('input:radio[name="operation-'+ID+'"]:checked').val();
            var showMatch = op === 'UPDATE' || op === 'UPSERT' || op === 'DELETE';
            var showAppend = op === 'APPEND';
            var showFields = op === 'CREATE' || op === 'DROPANDCREATE';
            $('#pgout-match-'+ID).toggle(showMatch);
            $('#append-options-'+ID).toggle(showAppend);
            $('#gvsigol-fields-container-'+ID).toggle(showFields);
            $('#pgout-options-'+ID).toggle(showMatch || showAppend || showFields);
        };
        $('input[name="operation-'+ID+'"]').change(syncPgOutSections);

        $('#get-schemas-'+ID+', #get-tables-out-'+ID).on("click", function(e){
            e.preventDefault();
        });
        
        $('#get-schemas-'+ID).on("click", function(){
                                
            var paramsGetSchemas = {"id": ID,
            "parameters": [
                {"db": $('#db-option-'+ID).val()}
            ]}

            var formDataGetSchemas = new FormData();
            
            formDataGetSchemas.append('jsonParams', JSON.stringify(paramsGetSchemas))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_schemas_name_postgres/',
                data: formDataGetSchemas,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false, 
                contentType: false, 
                processData: false,
                success: function (data) {

                    $('#schema-name-option-'+ID).empty()
                    get_sch = []

                    for (i = 0; i < data.length; i++){
                        $('#schema-name-option-'+ID).append('<option>'+data[i]+'</option>')
                        get_sch.push(data[i])


                    }
                }
            })
        });

        $('#get-tables-out-'+ID).on("click", function(){

            var paramsGetTables = {"id": ID,
            "parameters": [
                {"db": $('#db-option-'+ID).val(),
                "schema-name": $('#schema-name-option-'+ID).val()}
            ]}

            var formDataGetTables = new FormData();
            formDataGetTables.append('jsonParams', JSON.stringify(paramsGetTables))

            $.ajax({
                type: 'POST',
                url: '/gvsigonline/etl/etl_table_name_postgres/',
                data: formDataGetTables,
                beforeSend:function(xhr){
                    xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
                },
                cache: false,
                contentType: false,
                processData: false,
                success: function (data) {
                    get_tbl = []
                    $('#tablename-'+ID).empty()

                    for (i = 0; i < data.length; i++){
                        $('#tablename-'+ID).append('<option>'+data[i]+'</option>')
                        get_tbl.push(data[i])
                    }

                    if (typeof $('#tablename-'+ID).data('select2') !== 'undefined'){
                        $('#tablename-'+ID).trigger('change')
                    }
                }
            })
        });
        
      var context = this

        icon.on("click", function(){

            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)

                if ((JSON.stringify(schemaEdge) != JSON.stringify(schemaOld) || schema==[]) && !editablerestrictedly){
                    schema = schemaEdge
                    refillSelectPreserving($('#match-'+ID), schema, getStoredParamValue(ID, 'match'))
                    refillSelectPreserving($('#retention-field-'+ID), schema, getStoredParamValue(ID, 'retention-field'))
                }

            },100);


            optionList = []
            $('#db-option-'+ID+' option').each(function() {
                optionList.push($(this).val())
              });

            for(i=0;i<dbc.length;i++){

                if(dbc[i].type == 'PostgreSQL' || dbc[i].type == 'PostGIS'){

                    if (! optionList.includes(dbc[i].name)){
                        $('#db-option-'+ID).append(
                            '<option value="'+dbc[i].name+'">'+dbc[i].name+'</option>'
                        );
                    }
                }
            };

            if ($('input:radio[name="operation-'+ID+'"]:checked').val() === 'UPDATE' || 
                $('input:radio[name="operation-'+ID+'"]:checked').val() === 'UPSERT' ||
                $('input:radio[name="operation-'+ID+'"]:checked').val() === 'DELETE') {
                $('#match-'+ID).attr('disabled', false);
            } else {
                $('#match-'+ID).attr('disabled', true);
            }
            
            if ($('input:radio[name="operation-'+ID+'"]:checked').val() === 'APPEND') {
                $('#preserve-fid-'+ID).prop('disabled', false)
            } else {
                $('#preserve-fid-'+ID).prop('disabled', true)
            }
            
            // Mostrar/ocultar checkbox de campos gvSIG Online según la operación inicial
            var currentOperation = $('input:radio[name="operation-'+ID+'"]:checked').val();
            if (currentOperation === 'CREATE' || currentOperation === 'DROPANDCREATE'){
                $('#gvsigol-fields-container-'+ID).show()
            }
            else{
                $('#gvsigol-fields-container-'+ID).hide()
            }
            syncAppendOptions();
            syncPgOutSections();

            $('#dialog-output-postgis-'+ID).modal('show')

        });

        // Initialize select2 on both schema and table after the modal is fully visible
        $('#dialog-output-postgis-'+ID).on('shown.bs.modal', function () {

            if (typeof get_sch === 'undefined') {
                get_sch = []
                $("#schema-name-option-"+ID+" option").each(function(){
                    get_sch.push($(this).val())
                });
            }

            if (typeof get_tbl === 'undefined') {
                get_tbl = []
                $("#tablename-"+ID+" option").each(function(){
                    get_tbl.push($(this).val())
                });
            }

            var $modal = $('#dialog-output-postgis-'+ID);

            // Schema: search + free typing (tags) so a new schema can also be entered
            // dropdownParent keeps dropdown inside the modal → prevents Bootstrap enforceFocus stealing keystrokes
            $("#schema-name-option-"+ID).select2({
                tags: true,
                placeholder: gettext('Schema:'),
                width: '100%',
                allowClear: true,
                dropdownParent: $modal
            });

            $("#schema-name-option-"+ID).off("select2:selecting.pgout").on("select2:selecting.pgout", function (e) {
                $(this).val(null).trigger('change');
                var selectedValue = e.params.args.data.id;
                if (!get_sch.includes(selectedValue)) {
                    get_sch.push(selectedValue);
                }
            });

            // Table: search + free typing so a new table name can be entered
            var currentTablename = $("#tablename-"+ID).val();
            if (currentTablename && $("#tablename-"+ID+' option[value="'+currentTablename+'"]').length === 0){
                $("#tablename-"+ID).append('<option value="'+currentTablename+'">'+currentTablename+'</option>')
            }

            $("#tablename-"+ID).select2({
                tags: true,
                placeholder: gettext('Table name:'),
                width: '100%',
                allowClear: true,
                dropdownParent: $modal
            });

            if (currentTablename){
                $("#tablename-"+ID).val(currentTablename).trigger('change');
            }

            $("#tablename-"+ID).off("select2:selecting.pgout").on("select2:selecting.pgout", function (e) {
                $(this).val(null).trigger('change');
                var selectedValue = e.params.args.data.id;
                if (!get_tbl.includes(selectedValue)) {
                    get_tbl.push(selectedValue);
                }
            });

        });

        $('#output-postgis-accept-'+ID).click(function() {


            if (typeof get_sch === 'undefined'){
                get_sch = []
                $("#schema-name-option-"+ID+" option").each(function()
                    {  
                        get_sch.push($(this).val())
                    }
                );
            }

            if (typeof get_tbl === 'undefined'){
                get_tbl = []
            }
            var currentTablename = $('#tablename-'+ID).val();
            if (currentTablename && !get_tbl.includes(currentTablename)){
                get_tbl.push(currentTablename);
            }

            var paramsPostgis = {"id": ID,
            "parameters": [
                {"get_schema-name-option": get_sch,
                "get_tablename": get_tbl,
                "db-option": $('#db-option-'+ID).val(),
                "schema-name-option": $('#schema-name-option-'+ID).val(),
                "tablename": currentTablename,
                "match": $('#match-'+ID).val(),
                "operation": $('input:radio[name="operation-'+ID+'"]:checked').val(),
                "order": $('#order-'+ID).val(),
                "preserve-fid": $('#preserve-fid-'+ID).is(':checked'),
                "create-gvsigol-fields": $('#create-gvsigol-fields-'+ID).is(':checked'),
                "renumber": $('#renumber-'+ID).is(':checked'),
                "retention-days": $('#retention-days-'+ID).val(),
                "retention-field": $('#retention-field-'+ID).val()}
            ]}
            
            paramsPostgis['schema-old'] = schemaEdge
            paramsPostgis['schema'] = schema
            
            isAlreadyInCanvas(jsonParams, paramsPostgis, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor((ETL_NODE_STYLE.output && ETL_NODE_STYLE.output.gear) || '#b8651a')
            
            $('#dialog-output-postgis-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
	   	var label =new draw2d.shape.basic.Label({
	   	    text: gettext("Output"),
	   	    stroke:0.2,
	   	    radius:0,
	   	    bgColor:"#ffffff",
	   	    padding:{left:10, top:3, right:40, bottom:5},
	   	    fontColor:"#111111",
            resizeable:true
            
	   	 });

	     var input= label.createPort("input");

         input.setName("input_"+label.id);
         
	     if($.isNumeric(optionalIndex)){
             this.add(label, null, optionalIndex+1);
	     }
	     else{
	         this.add(label);
	     }
         
         listLabel.push([this.id, [input.name], []])

	     return label;
    },

    /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },
     
     /**
      * @method
      * Set the name of the DB table. Visually it is the header of the shape
      * 
      * @param name
      */
     setName: function(name)
     {
         this.classLabel.setText(name);
         
         return this;
     },
     
     /**
      * @method 
      * Return an objects with all important attributes for XML or JSON serialization
      * 
      * @returns {Object}
      */
     getPersistentAttributes : getPerAttr,
     
     /**
      * @method 
      * Read all attributes from the serialized properties and transfer them into the shape.
      *
      * @param {Object} memento
      * @return
      */
     setPersistentAttributes : function(memento)
     {
         
         this._super(memento);
         
         this.setName(memento.name);

         if(typeof memento.entities !== "undefined"){
             $.each(memento.entities, $.proxy(function(i,e){
                 var entity =this.addEntity(e.text);
                 entity.id = e.id;
                 entity.getInputPort(0).setName("input_"+e.id);
                 entity.getOutputPort(0).setName("output_"+e.id);
             },this));
         }

                 return this;
    }  

});

//// IDW INTERPOLATION ////

trans_IDW = draw2d.shape.layout.VerticalLayout.extend({

    NAME: "trans_IDW",
    
    init : function(attr)
    {
        this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("IDW Interpolation"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-idw-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('IDW Interpolation'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<label class="col-form-label">'+gettext('Value field')+':</label>'+
                            '<select id="value-field-'+ID+'" class="form-control"></select>'+
                            '<p class="help-block" style="margin-top:4px;font-size:12px;color:#666">'+gettext('Must be a numeric attribute (measure). Text fields such as codes are not allowed even if they contain digits.')+'</p>'+
                            '<label class="col-form-label">'+gettext('Power')+':</label>'+
                            '<input id="power-'+ID+'" type="number" value="2.0" min="1" step="0.1" class="form-control" >'+
                            '<label class="col-form-label">'+gettext('Cell size')+':</label>'+
                            '<input id="cell-size-'+ID+'" type="number" value="100.0" min="1" step="1" class="form-control" >'+
                            '<label class="col-form-label">'+gettext('Search radius')+':</label>'+
                            '<input id="search-radius-'+ID+'" type="number" value="1000.0" min="1" step="1" class="form-control" >'+
                            '<label class="col-form-label">'+gettext('Minimum points')+':</label>'+
                            '<input id="min-points-'+ID+'" type="number" value="3" min="1" step="1" class="form-control" >'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="idw-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
        var context = this
        var schemaEdge = [];

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                try{
                    schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)
                }catch{
                    schemaEdge = []
                }

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge

                    refillSelectPreserving($('#value-field-'+ID), schema, getStoredParamValue(ID, 'value-field'));
                }

            },100);

            $('#dialog-idw-'+ID).modal('show')

        });

        $('#idw-accept-'+ID).click(function() {

            var paramsIDW = {"id": ID,
            "parameters": [
                {
                    "value-field": $('#value-field-'+ID).val(),
                    "power": $('#power-'+ID).val(),
                    "cell-size": $('#cell-size-'+ID).val(),
                    "search-radius": $('#search-radius-'+ID).val(),
                    "min-points": $('#min-points-'+ID).val()
                }
            ]}

            schemaMod = ['id', 'x', 'y', 'interpolated_value']

            paramsIDW['schema'] = schemaMod
            paramsIDW['schema-old'] = schemaEdge

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsIDW, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-idw-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
        var label1 = new draw2d.shape.basic.Label({
            text: gettext("Input"),
            stroke: 0.2,
            radius: 0,
            bgColor: "#ffffff",
            padding: {left: 10, top: 3, right: 10, bottom: 5},
            fontColor: "#111111",
            resizeable: true
        });

        var label2 = new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke: 0.2,
            radius: 0,
            bgColor: "#ffffff",
            padding: {left: 40, top: 3, right: 10, bottom: 5},
            fontColor: "#111111",
            resizeable: true
        });

        var input = label1.createPort("input");
        input.setName("input_" + label1.id);

        var output = label2.createPort("output");
        output.setName("output_" + label2.id);

        if ($.isNumeric(optionalIndex)) {
            this.add(label1, null, optionalIndex + 1);
            this.add(label2, null, optionalIndex + 1);
        } else {
            this.add(label1);
            this.add(label2);
        }

        listLabel.push([this.id, [input.name], [output.name]]);

        return label1, label2;
    },

    /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },

    /**
     * @method
     * Return all model entities of the shape
     * 
     * @returns {draw2d.util.ArrayList}
     */
    getEntities : function()
    {
        var entities = new draw2d.util.ArrayList();
        
        // start with index=1 to ignore the header of the shape
        for(var i=1; i<this.children.getSize();i++){
            entities.add(this.children.get(i));
        }
        
        return entities;
    },
    
    /**
     * @method
     * Set the name of the DB table. Visually it is the header of the shape
     * 
     * @param {String} name
     */
    setTableName : function(name)
    {
        this.classLabel.setText(name);
    },
    
    /**
     * @method
     * Get the name of the DB table. Visually it is the header of the shape
     * 
     * @returns {String}
     */
    getTableName : function()
    {
        return this.classLabel.getText();
    },

    /**
     * @method
     * Set the name of a column 
     * 
     * @param {Number} index the index of the column to rename
     * @param {String} name the new name of the column
     */
    setEntityName : function(index, name)
    {
        this.children.get(index+1).setText(name);
    },
    
    /**
     * @method 
     * Return an objects with all important attributes for XML or JSON serialization
     * 
     * @returns {Object}
     */
    getPersistentAttributes : getPerAttr,
    
    /**
     * @method 
     * Read all attributes from the serialized properties and transfer them into the shape.
     *
     * @param {Object} memento
     * @return
     */
    setPersistentAttributes : function(memento)
    {
        this._super(memento);
        
        this.setName(memento.name);

        if(typeof memento.entities !== "undefined"){
            $.each(memento.entities, $.proxy(function(i,e){
                var entity = this.addEntity(e.text);
                entity.id = e.id;
                entity.getInputPort(0).setName("input_"+e.id);
                entity.getOutputPort(0).setName("output_"+e.id);
            },this));
        }

        return this;
    }

});

//// KRIGING INTERPOLATION ////

trans_Kriging = draw2d.shape.layout.VerticalLayout.extend({

    NAME: "trans_Kriging",
    
    init : function(attr)
    {
        this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3},attr));
        
        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Kriging Interpolation"), 
            stroke:1,
            fontColor:"#ffffff",
            bold:true,  
            bgColor:"#71c7ec", 
            radius: this.getRadius(), 
            padding:10,
            resizeable:true,
            editor:new draw2d.ui.LabelInplaceEditor()
        });
        
        var icon = new draw2d.shape.icon.Gear({
            minWidth:13, 
            minHeight:13, 
            width:13, 
            height:13, 
            color:"#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8))

        this.add(this.classLabel);

        var context = this
        
        var ID = this.id

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon)

        $('#canvas-parent').append('<div id="dialog-kriging-'+ID+'" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">'+
            '<div class="modal-dialog" role="document">'+
                '<div class="modal-content">'+
                    '<div class="modal-header">'+
                        '<button type="button" class="close" data-dismiss="modal" aria-label="Close">'+
                            '<span aria-hidden="true">&times;</span>'+
                        '</button>'+
                        '<h4 class="modal-title" >'+paramsTransTpl.replace('{}', gettext('Kriging Interpolation'))+'</h4>'+
                    '</div>'+
                    '<div class="modal-body">'+
                        '<form>'+
                            '<label class="col-form-label">'+gettext('Value field')+':</label>'+
                            '<select id="value-field-kriging-'+ID+'" class="form-control"></select>'+
                            '<p class="help-block" style="margin-top:4px;font-size:12px;color:#666">'+gettext('Must be a numeric attribute (measure). Text fields such as codes are not allowed even if they contain digits.')+'</p>'+
                            '<label class="col-form-label">'+gettext('Cell size')+':</label>'+
                            '<input id="cell-size-kriging-'+ID+'" type="number" value="100.0" min="1" step="1" class="form-control" >'+
                            '<label class="col-form-label">'+gettext('Search radius')+':</label>'+
                            '<input id="search-radius-kriging-'+ID+'" type="number" value="1000.0" min="1" step="1" class="form-control" >'+
                            '<label class="col-form-label">'+gettext('Minimum points')+':</label>'+
                            '<input id="min-points-kriging-'+ID+'" type="number" value="5" min="1" step="1" class="form-control" >'+
                            '<label class="col-form-label">'+gettext('Variogram model')+':</label>'+
                            '<select id="variogram-model-'+ID+'" class="form-control">'+
                                '<option value="spherical">'+gettext('Spherical')+'</option>'+
                                '<option value="exponential">'+gettext('Exponential')+'</option>'+
                                '<option value="gaussian">'+gettext('Gaussian')+'</option>'+
                            '</select>'+
                        '</form>'+
                    '</div>'+
                    '<div class="modal-footer">'+
                        '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">'+gettext('Close')+'</button>'+
                        '<button type="button" class="btn btn-default btn-sm" id="kriging-accept-'+ID+'">'+gettext('Accept')+'</button>'+
                    '</div>'+
                '</div>'+
            '</div>'+
        '</div>')
        
        var context = this
        var schemaEdge = [];

        icon.on("click", function(){
            
            setTimeout(function(){
                try{
                    schemas = getOwnSchemas(context.canvas, ID)
                    schema = schemas[0]
                    schemaOld = schemas[1]
                }catch{ 
                    schema=[]
                    schemaOld =[]
                }
                
                try{
                    schemaEdge = passSchemaWhenInputTask(context.canvas, listLabel, ID)
                }catch{
                    schemaEdge = []
                }

                if (true){ // always sync options from edge (propagation may already have updated schema-old)
                    schema = schemaEdge

                    refillSelectPreserving($('#value-field-kriging-'+ID), schema, getStoredParamValue(ID, 'value-field'));
                }



            },100);

            $('#dialog-kriging-'+ID).modal('show')

        });

        $('#kriging-accept-'+ID).click(function() {

            var paramsKriging = {"id": ID,
            "parameters": [
                {
                    "value-field": $('#value-field-kriging-'+ID).val(),
                    "cell-size": $('#cell-size-kriging-'+ID).val(),
                    "search-radius": $('#search-radius-kriging-'+ID).val(),
                    "min-points": $('#min-points-kriging-'+ID).val(),
                    "variogram-model": $('#variogram-model-'+ID).val()
                }
            ]}

            schemaMod = ['id', 'x', 'y', 'kriging_value', 'kriging_variance']

            paramsKriging['schema'] = schemaMod
            paramsKriging['schema-old'] = schemaEdge

            passSchemaToEdgeConnected(ID, listLabel, schemaMod, context.canvas)
            isAlreadyInCanvas(jsonParams, paramsKriging, ID)
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor('#4682B4')
            
            $('#dialog-kriging-'+ID).modal('hide')

        });
    },
     
    /**
     * @method
     * Add an entity to the db shape
     * 
     * @param {String} txt the label to show
     * @param {Number} [optionalIndex] index where to insert the entity
     */
    addEntity: function(optionalIndex)
    {
        var label1 = new draw2d.shape.basic.Label({
            text: gettext("Input"),
            stroke: 0.2,
            radius: 0,
            bgColor: "#ffffff",
            padding: {left: 10, top: 3, right: 10, bottom: 5},
            fontColor: "#111111",
            resizeable: true
        });

        var label2 = new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke: 0.2,
            radius: 0,
            bgColor: "#ffffff",
            padding: {left: 40, top: 3, right: 10, bottom: 5},
            fontColor: "#111111",
            resizeable: true
        });

        var input = label1.createPort("input");
        input.setName("input_" + label1.id);

        var output = label2.createPort("output");
        output.setName("output_" + label2.id);

        if ($.isNumeric(optionalIndex)) {
            this.add(label1, null, optionalIndex + 1);
            this.add(label2, null, optionalIndex + 1);
        } else {
            this.add(label1);
            this.add(label2);
        }

        listLabel.push([this.id, [input.name], [output.name]]);

        return label1, label2;
    },

    /**
     * @method
     * Remove the entity with the given index from the DB table shape.<br>
     * This method removes the entity without care of existing connections. Use
     * a draw2d.command.CommandDelete command if you want to delete the connections to this entity too
     * 
     * @param {Number} index the index of the entity to remove
     */
    removeEntity: function(index)
    {
        this.remove(this.children.get(index+1).figure);
    },

    /**
     * @method
     * Returns the entity figure with the given index
     * 
     * @param {Number} index the index of the entity to return
     */
    getEntity: function(index)
    {
        return this.children.get(index+1).figure;
    },

    /**
     * @method
     * Return all model entities of the shape
     * 
     * @returns {draw2d.util.ArrayList}
     */
    getEntities : function()
    {
        var entities = new draw2d.util.ArrayList();
        
        // start with index=1 to ignore the header of the shape
        for(var i=1; i<this.children.getSize();i++){
            entities.add(this.children.get(i));
        }
        
        return entities;
    },
    
    /**
     * @method
     * Set the name of the DB table. Visually it is the header of the shape
     * 
     * @param {String} name
     */
    setTableName : function(name)
    {
        this.classLabel.setText(name);
    },
    
    /**
     * @method
     * Get the name of the DB table. Visually it is the header of the shape
     * 
     * @returns {String}
     */
    getTableName : function()
    {
        return this.classLabel.getText();
    },

    /**
     * @method
     * Set the name of a column 
     * 
     * @param {Number} index the index of the column to rename
     * @param {String} name the new name of the column
     */
    setEntityName : function(index, name)
    {
        this.children.get(index+1).setText(name);
    },
    
    /**
     * @method 
     * Return an objects with all important attributes for XML or JSON serialization
     * 
     * @returns {Object}
     */
    getPersistentAttributes : getPerAttr,
    
    /**
     * @method 
     * Read all attributes from the serialized properties and transfer them into the shape.
     *
     * @param {Object} memento
     * @return
     */
    setPersistentAttributes : function(memento)
    {
        this._super(memento);
        
        this.setName(memento.name);

        if(typeof memento.entities !== "undefined"){
            $.each(memento.entities, $.proxy(function(i,e){
                var entity = this.addEntity(e.text);
                entity.id = e.id;
                entity.getInputPort(0).setName("input_"+e.id);
                entity.getOutputPort(0).setName("output_"+e.id);
            },this));
        }

        return this;
    }
    
});
// ─────────────────────────────────────────────────────────────────────────────
// output_Visualizer
// ─────────────────────────────────────────────────────────────────────────────
output_Visualizer = draw2d.shape.layout.VerticalLayout.extend({

    NAME: "output_Visualizer",

    init: function(attr) {
        this._super($.extend({bgColor:"#dbddde", color:"#d7d7d7", stroke:1, radius:3}, attr));

        this.classLabel = new draw2d.shape.basic.Label({
            text: gettext("Visualizer"),
            stroke: 1,
            fontColor: "#ffffff",
            bold: true,
            bgColor: (ETL_NODE_STYLE.output && ETL_NODE_STYLE.output.header) || "#e8832a",
            radius: this.getRadius(),
            padding: 10,
            resizeable: true,
            editor: new draw2d.ui.LabelInplaceEditor()
        });

        var icon = new draw2d.shape.icon.Gear({
            minWidth: 13,
            minHeight: 13,
            width: 13,
            height: 13,
            color: "#e2504c"
        });

        this.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8));
        this.add(this.classLabel);

        var ID = this.id;

        setColorIfIsOpened(jsonParams, this.cssClass, ID, icon);

        $('#canvas-parent').append(
            '<div id="dialog-output-visualizer-' + ID + '" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">' +
                '<div class="modal-dialog" role="document">' +
                    '<div class="modal-content">' +
                        '<div class="modal-header">' +
                            '<button type="button" class="close" data-dismiss="modal" aria-label="Close">' +
                                '<span aria-hidden="true">&times;</span>' +
                            '</button>' +
                            '<h4 class="modal-title">' + paramsTransTpl.replace('{}', gettext('Visualizer')) + '</h4>' +
                        '</div>' +
                        '<div class="modal-body">' +
                            '<form>' +
                                '<div style="margin-top:8px">' +
                                    '<label class="col-form-label">' + gettext('Layer name:') + '</label>' +
                                    '<input id="layer-name-' + ID + '" type="text" value="" placeholder="' + gettext('Layer 1') + '" class="form-control">' +
                                '</div>' +
                                '<div style="margin-top:8px">' +
                                    '<label class="col-form-label">' + gettext('Layer group:') + '</label>' +
                                    '<input id="layer-group-' + ID + '" type="text" value="" placeholder="' + gettext('Visualizer') + '" class="form-control">' +
                                '</div>' +
                            '</form>' +
                        '</div>' +
                        '<div class="modal-footer">' +
                            '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">' + gettext('Close') + '</button>' +
                            '<button type="button" class="btn btn-default btn-sm" id="output-visualizer-accept-' + ID + '">' + gettext('Accept') + '</button>' +
                        '</div>' +
                    '</div>' +
                '</div>' +
            '</div>'
        );

        // Open modal on gear click (same pattern as output_Postgis)
        icon.on("click", function() {
            for (var k = 0; k < jsonParams.length; k++) {
                if (jsonParams[k]['id'] == ID && jsonParams[k]['parameters'] && jsonParams[k]['parameters'][0]) {
                    var p = jsonParams[k]['parameters'][0];
                    $('#layer-name-'  + ID).val(p['layer-name']  || '');
                    $('#layer-group-' + ID).val(p['layer-group'] || '');
                    break;
                }
            }
            $('#dialog-output-visualizer-' + ID).modal('show');
        });

        // Accept button → save params and turn gear orange
        $('#output-visualizer-accept-' + ID).on('click', function() {
            var paramsVisualizer = {
                "id": ID,
                "parameters": [{
                    'layer-name':  $('#layer-name-'  + ID).val().trim(),
                    'layer-group': $('#layer-group-' + ID).val().trim()
                }]
            };

            isAlreadyInCanvas(jsonParams, paramsVisualizer, ID);
            if (typeof propagateSchemaFrom === 'function' && typeof context !== 'undefined' && context.canvas) { propagateSchemaFrom(ID, context.canvas, { skipStart: true }); }

            icon.setColor((ETL_NODE_STYLE.output && ETL_NODE_STYLE.output.gear) || '#b8651a');

            $('#dialog-output-visualizer-' + ID).modal('hide');
        });
    },

    addEntity: function(optionalIndex) {
        var label = new draw2d.shape.basic.Label({
            text: gettext("Output"),
            stroke: 0.2,
            radius: 0,
            bgColor: "#ffffff",
            padding: {left: 10, top: 3, right: 40, bottom: 5},
            fontColor: "#111111",
            resizeable: true
        });

        var input = label.createPort("input");
        input.setName("input_" + label.id);

        if ($.isNumeric(optionalIndex)) {
            this.add(label, null, optionalIndex + 1);
        } else {
            this.add(label);
        }

        listLabel.push([this.id, [input.name], []]);

        return label;
    },

    removeEntity: function(index) {
        this.remove(this.children.get(index + 1).figure);
    },

    getEntity: function(index) {
        return this.children.get(index + 1).figure;
    },

    getEntities: function() {
        var entities = new draw2d.util.ArrayList();
        for (var i = 1; i < this.children.getSize(); i++) {
            entities.add(this.children.get(i));
        }
        return entities;
    },

    setTableName: function(name) {
        this.classLabel.setText(name);
    },

    getTableName: function() {
        return this.classLabel.getText();
    },

    getPersistentAttributes: getPerAttr,

    setPersistentAttributes: function(memento) {
        this._super(memento);
        this.setName(memento.name);

        if (typeof memento.entities !== "undefined") {
            $.each(memento.entities, $.proxy(function(i, e) {
                var entity = this.addEntity(e.text);
                entity.id = e.id;
                entity.getInputPort(0).setName("input_" + e.id);
            }, this));
        }

        return this;
    }
});



//////////////////////////////////////////// PLATAFORMAS DE SENSORES ////////////////////////////////////////////
// FIWARE (NGSI v2 y NGSI-LD), OGC SensorThings y Sentilo. Los tres nodos comparten el diálogo (etlSensorInit);
// cada uno declara sus parámetros en PARAMS. Al aceptar se lee la fuente en el servidor (etl_schema_sensors)
// para obtener las columnas; si falla, el error se ve en el diálogo y los parámetros quedan guardados.
// Los auxiliares no crean puertos: el catálogo del asistente cuenta los puertos de cada bloque de nodo.

function etlSensorField(key, ID, label, help, attrs) {
    attrs = attrs || {};
    var input;
    if (attrs.options) {
        input = '<select id="' + key + '-' + ID + '" class="form-control">';
        for (var i = 0; i < attrs.options.length; i++) {
            input += '<option value="' + attrs.options[i][0] + '">' + attrs.options[i][1] + '</option>';
        }
        input += '</select>';
    } else {
        input = '<input type="' + (attrs.type || 'text') + '" id="' + key + '-' + ID + '" class="form-control"' +
            (attrs.placeholder ? ' placeholder="' + attrs.placeholder + '"' : '') +
            (attrs.value !== undefined ? ' value="' + attrs.value + '"' : '') +
            (attrs.min !== undefined ? ' min="' + attrs.min + '"' : '') + '>';
    }
    return '<div class="' + (attrs.col || 'col-md-12') + '" style="margin-top:8px">' +
        '<label for="' + key + '-' + ID + '" class="col-form-label">' + label + '</label>' + input +
        (help ? '<small class="text-muted" style="display:block">' + help + '</small>' : '') +
        '</div>';
}

var ETL_SENSOR_FORMS = {
    input_Fiware: {
        label: 'FIWARE',
        connectionRequired: false,
        fields: function (ID) {
            return etlSensorField('url', ID, gettext('Context Broker URL'), gettext('Root of Orion or Orion-LD, for example https://broker.example.org'), {placeholder: 'https://'}) +
                etlSensorField('entity-type', ID, gettext('Entity type'), gettext('For example AirQualityObserved (Smart Data Models).'), {col: 'col-md-6'}) +
                etlSensorField('ngsi-version', ID, gettext('NGSI version'), '', {col: 'col-md-6', options: [['auto', gettext('Detect')], ['v2', 'NGSI v2'], ['ld', 'NGSI-LD']]}) +
                etlSensorField('fiware-service', ID, gettext('Tenant (Fiware-Service)'), gettext('Optional.'), {col: 'col-md-6'}) +
                etlSensorField('fiware-servicepath', ID, 'Fiware-ServicePath', gettext('Optional. NGSI v2 only.'), {col: 'col-md-6', placeholder: '/'}) +
                etlSensorField('query', ID, gettext('Filter (q)'), gettext('Optional. Broker query, for example NO2>100.')) +
                etlSensorField('geometry-attr', ID, gettext('Location attribute'), '', {col: 'col-md-6', value: 'location'}) +
                etlSensorField('date-attr', ID, gettext('Observation date attribute'), '', {col: 'col-md-6', value: 'dateObserved'}) +
                etlSensorField('ld-context', ID, gettext('@context (NGSI-LD)'), gettext('Optional. URL of the JSON-LD context of the entity type.')) +
                etlSensorField('group-by', ID, gettext('Group by attribute'), gettext('Optional. One row per value of this attribute, for example component: all the sensors of a station in one row.'));
        }
    },
    input_SensorThings: {
        label: 'SensorThings',
        connectionRequired: false,
        fields: function (ID) {
            return etlSensorField('url', ID, gettext('SensorThings URL'), gettext('Up to the version, for example https://example.org/FROST-Server/v1.1'), {placeholder: 'https://'}) +
                etlSensorField('sta-filter', ID, gettext('Things filter ($filter)'), gettext("Optional. For example startswith(name,'Station')."));
        }
    },
    input_Sentilo: {
        label: 'Sentilo',
        connectionRequired: true,
        fields: function (ID) {
            return etlSensorField('url', ID, gettext('Sentilo API URL'), gettext('The same server as the connection.'), {placeholder: 'https://'}) +
                etlSensorField('provider', ID, gettext('Provider'), '', {col: 'col-md-6'}) +
                etlSensorField('sensor-type', ID, gettext('Sensor type'), gettext('Optional. For example noise.'), {col: 'col-md-6'}) +
                etlSensorField('per', ID, gettext('One row per'), '', {options: [['component', gettext('Component (one column per sensor type)')], ['sensor', gettext('Sensor')]]});
        }
    }
};

/* Cabecera, diálogo y «Aceptar» de un nodo de sensores (se llama desde su init, tras this._super). */
function etlSensorInit(shape, NAME, keys) {
    var form = ETL_SENSOR_FORMS[NAME];
    shape.classLabel = new draw2d.shape.basic.Label({
        text: form.label,
        stroke: 1,
        fontColor: "#ffffff",
        bold: true,
        bgColor: "#83d0c9",
        radius: shape.getRadius(),
        padding: 10,
        resizeable: true,
        editor: new draw2d.ui.LabelInplaceEditor()
    });
    var icon = new draw2d.shape.icon.Gear({minWidth: 13, minHeight: 13, width: 13, height: 13, color: "#e2504c"});
    shape.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8));
    shape.add(shape.classLabel);

    var ID = shape.id;
    setColorIfIsOpened(jsonParams, shape.cssClass, ID, icon);

    var dialogId = 'dialog-' + NAME.toLowerCase().replace('_', '-') + '-' + ID;
    $('#canvas-parent').append('<div id="' + dialogId + '" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">' +
        '<div class="modal-dialog modal-lg" role="document">' +
            '<div class="modal-content">' +
                '<div class="modal-header">' +
                    '<button type="button" class="close" data-dismiss="modal" aria-label="' + gettext('Close') + '">' +
                        '<span aria-hidden="true">&times;</span>' +
                    '</button>' +
                    '<h4 class="modal-title">' + paramsTransTpl.replace('{}', form.label) + '</h4>' +
                '</div>' +
                '<div class="modal-body">' +
                    '<form class="row">' +
                        etlSensorField('api', ID, gettext('Connection (API with key)'),
                            form.connectionRequired ? gettext('Required: it holds the identity key.') : gettext('Only if the service asks for a key.'),
                            {options: form.connectionRequired ? [] : [['', gettext('No credentials')]]}) +
                        form.fields(ID) +
                        etlSensorField('max-items', ID, gettext('Maximum elements'), gettext('Empty: the server limit.'), {col: 'col-md-6', type: 'number', min: 1}) +
                    '</form>' +
                    '<div id="sensors-error-' + ID + '" class="alert alert-warning" role="alert" style="display:none;margin-top:12px"></div>' +
                '</div>' +
                '<div class="modal-footer">' +
                    '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">' + gettext('Close') + '</button>' +
                    '<button type="button" class="btn btn-default btn-sm" id="input-sensors-accept-' + ID + '">' + gettext('Accept') + '</button>' +
                '</div>' +
            '</div>' +
        '</div>' +
    '</div>');

    for (var i = 0; i < dbc.length; i++) {
        if (dbc[i].type == 'api-key') {
            $('#api-' + ID).append($('<option></option>').val(dbc[i].name).text(dbc[i].name));
        }
    }

    icon.on("click", function () {
        $('#sensors-error-' + ID).hide();
        $('#' + dialogId).modal('show');
    });

    $('#input-sensors-accept-' + ID).click(function () {
        var button = $(this);
        var values = {};
        for (var k = 0; k < keys.length; k++) {
            values[keys[k]] = $.trim($('#' + keys[k] + '-' + ID).val() || '');
        }
        var params = {id: ID, parameters: [values]};
        isAlreadyInCanvas(jsonParams, params, ID);

        var formData = new FormData();
        formData.append('jsonParamsSensors', JSON.stringify({type: NAME, parameters: [values]}));
        button.prop('disabled', true);
        $('#sensors-error-' + ID).hide();
        $.ajax({
            type: 'POST',
            url: '/gvsigonline/etl/etl_schema_sensors/',
            data: formData,
            beforeSend: function (xhr) {
                xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
            },
            cache: false,
            contentType: false,
            processData: false,
            success: function (data) {
                params.schema = data.schema;
                params.parameters[0].schema = data.schema;
                isAlreadyInCanvas(jsonParams, params, ID);
                passSchemaToEdgeConnected(ID, listLabel, data.schema, shape.canvas);
                if (typeof propagateSchemaFrom === 'function' && shape.canvas) {
                    propagateSchemaFrom(ID, shape.canvas, {skipStart: true});
                }
                icon.setColor('#1a9a6c');
                $('#' + dialogId).modal('hide');
            },
            error: function (xhr) {
                var message = (xhr.responseJSON && xhr.responseJSON.error) || gettext('The source could not be read');
                $('#sensors-error-' + ID).text(message).show();
            },
            complete: function () {
                button.prop('disabled', false);
            }
        });
    });
}

/* Métodos comunes que no crean puertos. */
var ETL_SENSOR_METHODS = {
    removeEntity: function (index) {
        this.remove(this.children.get(index + 1).figure);
    },
    getEntity: function (index) {
        return this.children.get(index + 1).figure;
    },
    setName: function (name) {
        this.classLabel.setText(name);
        return this;
    },
    getPersistentAttributes: getPerAttr
};

function etlSensorRestore(shape, memento) {
    shape.setName(memento.name);
    if (typeof memento.entities !== "undefined") {
        $.each(memento.entities, function (i, e) {
            var entity = shape.addEntity(e.text);
            entity.id = e.id;
            entity.getOutputPort(0).setName("output_" + e.id);
        });
    }
    return shape;
}

input_Fiware = draw2d.shape.layout.VerticalLayout.extend({
    NAME: "input_Fiware",
    PARAMS: ['api', 'url', 'entity-type', 'ngsi-version', 'fiware-service', 'fiware-servicepath', 'query',
             'geometry-attr', 'date-attr', 'ld-context', 'group-by', 'max-items'],
    init: function (attr) {
        this._super($.extend({bgColor: "#dbddde", color: "#d7d7d7", stroke: 1, radius: 3}, attr));
        etlSensorInit(this, this.NAME, this.PARAMS);
    },
    addEntity: function (optionalIndex) {
        var label = new draw2d.shape.basic.Label({text: gettext("Input"), stroke: 0.2, radius: 0, bgColor: "#ffffff",
            padding: {left: 40, top: 3, right: 10, bottom: 5}, fontColor: "#111111", resizeable: true});
        var output = label.createPort("output");
        output.setName("output_" + label.id);
        if ($.isNumeric(optionalIndex)) { this.add(label, null, optionalIndex + 1); } else { this.add(label); }
        listLabel.push([this.id, [], [output.name]]);
        return label;
    },
    removeEntity: ETL_SENSOR_METHODS.removeEntity,
    getEntity: ETL_SENSOR_METHODS.getEntity,
    setName: ETL_SENSOR_METHODS.setName,
    getPersistentAttributes: ETL_SENSOR_METHODS.getPersistentAttributes,
    setPersistentAttributes: function (memento) {
        this._super(memento);
        return etlSensorRestore(this, memento);
    }
});

input_SensorThings = draw2d.shape.layout.VerticalLayout.extend({
    NAME: "input_SensorThings",
    PARAMS: ['api', 'url', 'sta-filter', 'max-items'],
    init: function (attr) {
        this._super($.extend({bgColor: "#dbddde", color: "#d7d7d7", stroke: 1, radius: 3}, attr));
        etlSensorInit(this, this.NAME, this.PARAMS);
    },
    addEntity: function (optionalIndex) {
        var label = new draw2d.shape.basic.Label({text: gettext("Input"), stroke: 0.2, radius: 0, bgColor: "#ffffff",
            padding: {left: 40, top: 3, right: 10, bottom: 5}, fontColor: "#111111", resizeable: true});
        var output = label.createPort("output");
        output.setName("output_" + label.id);
        if ($.isNumeric(optionalIndex)) { this.add(label, null, optionalIndex + 1); } else { this.add(label); }
        listLabel.push([this.id, [], [output.name]]);
        return label;
    },
    removeEntity: ETL_SENSOR_METHODS.removeEntity,
    getEntity: ETL_SENSOR_METHODS.getEntity,
    setName: ETL_SENSOR_METHODS.setName,
    getPersistentAttributes: ETL_SENSOR_METHODS.getPersistentAttributes,
    setPersistentAttributes: function (memento) {
        this._super(memento);
        return etlSensorRestore(this, memento);
    }
});

input_Sentilo = draw2d.shape.layout.VerticalLayout.extend({
    NAME: "input_Sentilo",
    PARAMS: ['api', 'url', 'provider', 'sensor-type', 'per', 'max-items'],
    init: function (attr) {
        this._super($.extend({bgColor: "#dbddde", color: "#d7d7d7", stroke: 1, radius: 3}, attr));
        etlSensorInit(this, this.NAME, this.PARAMS);
    },
    addEntity: function (optionalIndex) {
        var label = new draw2d.shape.basic.Label({text: gettext("Input"), stroke: 0.2, radius: 0, bgColor: "#ffffff",
            padding: {left: 40, top: 3, right: 10, bottom: 5}, fontColor: "#111111", resizeable: true});
        var output = label.createPort("output");
        output.setName("output_" + label.id);
        if ($.isNumeric(optionalIndex)) { this.add(label, null, optionalIndex + 1); } else { this.add(label); }
        listLabel.push([this.id, [], [output.name]]);
        return label;
    },
    removeEntity: ETL_SENSOR_METHODS.removeEntity,
    getEntity: ETL_SENSOR_METHODS.getEntity,
    setName: ETL_SENSOR_METHODS.setName,
    getPersistentAttributes: ETL_SENSOR_METHODS.getPersistentAttributes,
    setPersistentAttributes: function (memento) {
        this._super(memento);
        return etlSensorRestore(this, memento);
    }
});


//////////////////////////////////////////// ARCGIS ////////////////////////////////////////////
// Capa de un servicio ArcGIS REST (FeatureServer o MapServer). «Ver capas» llena el desplegable de capas y, al
// elegir una, el de campos. Al aceptar, el servidor comprueba la capa y el filtro y devuelve las columnas.

input_Arcgis = draw2d.shape.layout.VerticalLayout.extend({
    NAME: "input_Arcgis",
    PARAMS: ['url', 'get_layer', 'layer', 'get_fields', 'fields', 'where', 'epsg', 'geometry'],
    init: function (attr) {
        this._super($.extend({bgColor: "#dbddde", color: "#d7d7d7", stroke: 1, radius: 3}, attr));
        etlArcgisInit(this);
    },
    addEntity: function (optionalIndex) {
        var label = new draw2d.shape.basic.Label({text: gettext("Input"), stroke: 0.2, radius: 0, bgColor: "#ffffff",
            padding: {left: 40, top: 3, right: 10, bottom: 5}, fontColor: "#111111", resizeable: true});
        var output = label.createPort("output");
        output.setName("output_" + label.id);
        if ($.isNumeric(optionalIndex)) { this.add(label, null, optionalIndex + 1); } else { this.add(label); }
        listLabel.push([this.id, [], [output.name]]);
        return label;
    },
    removeEntity: ETL_SENSOR_METHODS.removeEntity,
    getEntity: ETL_SENSOR_METHODS.getEntity,
    setName: ETL_SENSOR_METHODS.setName,
    getPersistentAttributes: ETL_SENSOR_METHODS.getPersistentAttributes,
    setPersistentAttributes: function (memento) {
        this._super(memento);
        return etlSensorRestore(this, memento);
    }
});

/* Cabecera, diálogo y «Aceptar» del nodo ArcGIS (se llama desde su init, tras this._super). */
function etlArcgisInit(shape) {
    shape.classLabel = new draw2d.shape.basic.Label({
        text: 'ArcGIS REST',
        stroke: 1,
        fontColor: "#ffffff",
        bold: true,
        bgColor: "#83d0c9",
        radius: shape.getRadius(),
        padding: 10,
        resizeable: true,
        editor: new draw2d.ui.LabelInplaceEditor()
    });
    var icon = new draw2d.shape.icon.Gear({minWidth: 13, minHeight: 13, width: 13, height: 13, color: "#e2504c"});
    shape.classLabel.add(icon, new draw2d.layout.locator.XYRelPortLocator(82, 8));
    shape.add(shape.classLabel);

    var ID = shape.id;
    setColorIfIsOpened(jsonParams, shape.cssClass, ID, icon);

    var dialogId = 'dialog-input-arcgis-' + ID;
    $('#canvas-parent').append('<div id="' + dialogId + '" class="modal fade" tabindex="-1" role="dialog" aria-hidden="true">' +
        '<div class="modal-dialog modal-lg" role="document">' +
            '<div class="modal-content">' +
                '<div class="modal-header">' +
                    '<button type="button" class="close" data-dismiss="modal" aria-label="' + gettext('Close') + '">' +
                        '<span aria-hidden="true">&times;</span>' +
                    '</button>' +
                    '<h4 class="modal-title">' + paramsTransTpl.replace('{}', 'ArcGIS REST') + '</h4>' +
                '</div>' +
                '<div class="modal-body">' +
                    '<form class="row" onsubmit="return false">' +
                        etlSensorField('url', ID, gettext('ArcGIS service URL'), gettext('It ends in /FeatureServer or /MapServer. The URL of a layer also works.'), {placeholder: 'https://', col: 'col-md-9'}) +
                        '<div class="col-md-3" style="margin-top:32px">' +
                            '<button type="button" class="btn btn-default btn-sm" id="arcgis-layers-' + ID + '"><i class="fa fa-refresh margin-r-5"></i> ' + gettext('Show layers') + '</button>' +
                        '</div>' +
                        etlSensorField('layer', ID, gettext('Layer'), '', {options: []}) +
                        '<div class="col-md-12" style="margin-top:8px">' +
                            '<label for="fields-' + ID + '" class="col-form-label">' + gettext('Fields to read') + '</label>' +
                            '<select id="fields-' + ID + '" class="form-control" multiple size="7"></select>' +
                            '<small class="text-muted" style="display:block">' + gettext('None selected: all of them. Use Ctrl to select several.') + '</small>' +
                        '</div>' +
                        etlSensorField('where', ID, gettext('Filter'), gettext("Optional. SQL condition of the service, for example PROVINCIA = 'CUENCA'."), {col: 'col-md-8'}) +
                        etlSensorField('epsg', ID, 'EPSG', gettext('Empty: the one of the layer.'), {col: 'col-md-4', placeholder: '25830'}) +
                        '<div class="col-md-12" style="margin-top:8px">' +
                            '<input type="checkbox" id="geometry-' + ID + '" value="true" checked/> ' +
                            '<label for="geometry-' + ID + '">' + gettext('Read the geometry too') + '</label>' +
                        '</div>' +
                    '</form>' +
                    '<div id="arcgis-info-' + ID + '" class="text-muted" style="margin-top:8px"></div>' +
                    '<div id="arcgis-error-' + ID + '" class="alert alert-warning" role="alert" style="display:none;margin-top:12px"></div>' +
                '</div>' +
                '<div class="modal-footer">' +
                    '<button type="button" class="btn btn-default btn-sm" data-dismiss="modal">' + gettext('Close') + '</button>' +
                    '<button type="button" class="btn btn-default btn-sm" id="input-arcgis-accept-' + ID + '">' + gettext('Accept') + '</button>' +
                '</div>' +
            '</div>' +
        '</div>' +
    '</div>');

    var field = function (name) { return $('#' + name + '-' + ID); };
    var lastRequest = 0;

    function showError(message) {
        field('arcgis-info').text('');
        field('arcgis-error').text(message).show();
    }

    // Solo cuenta la última petición: al cambiar rápido de capa, las respuestas pueden llegar desordenadas
    function ask(action, values, done) {
        var request = ++lastRequest;
        var formData = new FormData();
        formData.append('jsonParamsArcgis', JSON.stringify({action: action, parameters: [values]}));
        field('arcgis-error').hide();
        field('arcgis-info').text(gettext('Loading...'));
        field('input-arcgis-accept').prop('disabled', true);
        $.ajax({
            type: 'POST',
            url: '/gvsigonline/etl/etl_arcgis/',
            data: formData,
            beforeSend: function (xhr) {
                xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
            },
            cache: false,
            contentType: false,
            processData: false,
            success: function (data) {
                if (request === lastRequest) {
                    field('arcgis-info').text('');
                    done(data);
                }
            },
            error: function (xhr) {
                if (request === lastRequest) {
                    showError((xhr.responseJSON && xhr.responseJSON.error) || gettext('The source could not be read'));
                }
            },
            complete: function () {
                if (request === lastRequest) {
                    field('input-arcgis-accept').prop('disabled', !!editablerestrictedly && editablerestrictedly !== 'false');
                }
            }
        });
    }

    function options(name) {
        return field(name).find('option').map(function () { return [[this.value, $(this).text()]]; }).get();
    }

    function loadFields() {
        field('fields').empty();
        if (!field('layer').val()) {
            field('arcgis-info').text('');
            return;
        }
        ask('layer', {url: $.trim(field('url').val()), layer: field('layer').val()}, function (data) {
            for (var i = 0; i < data.fields.length; i++) {
                field('fields').append($('<option></option>').val(data.fields[i]).text(data.fields[i]));
            }
            field('arcgis-info').text(gettext('Elements') + ': ' + data.count + (data.geometry ? ' · EPSG:' + data.srid : ''));
        });
    }

    function loadLayers() {
        field('layer').empty();
        field('fields').empty();
        ask('layers', {url: $.trim(field('url').val())}, function (data) {
            field('layer').append($('<option></option>').val('').text(gettext('Select a layer')));
            for (var i = 0; i < data.layers.length; i++) {
                field('layer').append($('<option></option>').val(String(data.layers[i].id))
                    .text(data.layers[i].id + ' - ' + data.layers[i].name));
            }
            var chosen = data.layer !== null ? data.layer : (data.layers.length === 1 ? data.layers[0].id : null);
            if (chosen !== null) {
                field('layer').val(String(chosen));
                loadFields();
            }
        });
    }

    field('arcgis-layers').click(loadLayers);
    field('layer').change(loadFields);
    // Otra URL: la capa y los campos elegidos ya no valen
    field('url').change(function () {
        field('layer').empty();
        field('fields').empty();
        field('arcgis-info').text('');
    });

    icon.on("click", function () {
        field('arcgis-error').hide();
        $('#' + dialogId).modal('show');
    });

    field('input-arcgis-accept').click(function () {
        var values = {
            'url': $.trim(field('url').val()),
            // Antes que layer y fields: al reabrir, las opciones se crean con su nombre
            'get_layer': options('layer').filter(function (o) { return o[0] !== ''; }),
            'layer': field('layer').val() || '',
            'get_fields': options('fields').map(function (o) { return o[0]; }),
            'fields': field('fields').val() || [],
            'where': $.trim(field('where').val()),
            'epsg': $.trim(field('epsg').val()),
            'geometry': field('geometry').is(':checked') ? 'true' : 'false'
        };
        var params = {id: ID, parameters: [values]};
        isAlreadyInCanvas(jsonParams, params, ID);

        ask('schema', values, function (data) {
            params.schema = data.schema;
            values.schema = data.schema;
            isAlreadyInCanvas(jsonParams, params, ID);
            passSchemaToEdgeConnected(ID, listLabel, data.schema, shape.canvas);
            if (typeof propagateSchemaFrom === 'function' && shape.canvas) {
                propagateSchemaFrom(ID, shape.canvas, {skipStart: true});
            }
            icon.setColor('#1a9a6c');
            field('arcgis-info').text(gettext('Elements') + ': ' + data.count);
            $('#' + dialogId).modal('hide');
        });
    });
}
