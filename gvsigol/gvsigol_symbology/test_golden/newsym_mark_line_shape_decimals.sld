<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="1.0.0">
  <sld:NamedLayer>
    <sld:Name>test_layer</sld:Name>
    <sld:UserStyle>
      <sld:Name>newsym_mark_line_shape_decimals</sld:Name>
      <sld:Title>newsym_mark_line_shape_decimals title</sld:Title>
      <sld:FeatureTypeStyle>
        <sld:Rule>
          <sld:Name>newsym_r</sld:Name>
          <sld:Title>newsym_r</sld:Title>
          <sld:PointSymbolizer>
            <sld:Graphic>
              <sld:Mark>
                <sld:WellKnownName>shape://times</sld:WellKnownName>
                <sld:Stroke>
                  <sld:CssParameter name="stroke">#000000</sld:CssParameter>
                  <sld:CssParameter name="stroke-width">1.5</sld:CssParameter>
                  <sld:CssParameter name="stroke-opacity">1.0</sld:CssParameter>
                </sld:Stroke>
              </sld:Mark>
              <sld:Opacity>0.5</sld:Opacity>
              <sld:Size>9.5</sld:Size>
              <sld:Rotation>0</sld:Rotation>
            </sld:Graphic>
            <sld:VendorOption name="gvsigol-symbol">{"columns":{"fill":"#3366cc","fill_opacity":0.8,"opacity":0.5,"rotation":0,"size":9.5,"stroke":"#000000","stroke_dash_array":"none","stroke_opacity":1.0,"stroke_width":1.5,"well_known_name":"circle"},"kind":"mark","options":{"displacement":{"x":0,"y":0},"fill":false,"rotation_field":null,"shape":"shape://times","v":1},"parts":1,"v":1}</sld:VendorOption>
          </sld:PointSymbolizer>
        </sld:Rule>
      </sld:FeatureTypeStyle>
    </sld:UserStyle>
  </sld:NamedLayer>
</sld:StyledLayerDescriptor>
