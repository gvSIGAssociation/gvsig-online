<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="1.0.0">
  <sld:NamedLayer>
    <sld:Name>test_layer</sld:Name>
    <sld:UserStyle>
      <sld:Name>newsym_polygon_none</sld:Name>
      <sld:Title>newsym_polygon_none title</sld:Title>
      <sld:FeatureTypeStyle>
        <sld:Rule>
          <sld:Name>newsym_r</sld:Name>
          <sld:Title>newsym_r</sld:Title>
          <sld:PolygonSymbolizer>
            <sld:Stroke>
              <sld:CssParameter name="stroke">#222222</sld:CssParameter>
              <sld:CssParameter name="stroke-width">3</sld:CssParameter>
              <sld:CssParameter name="stroke-opacity">1.0</sld:CssParameter>
              <sld:CssParameter name="stroke-dasharray">10 5</sld:CssParameter>
              <sld:CssParameter name="stroke-linejoin">round</sld:CssParameter>
            </sld:Stroke>
            <sld:VendorOption name="gvsigol-symbol">{"columns":{"fill":"#ffffcc","fill_opacity":1.0,"stroke":"#222222","stroke_dash_array":"10 5","stroke_opacity":1.0,"stroke_width":3},"kind":"polygon","options":{"fill":{"type":"none"},"stroke":{"dash_offset":0,"linecap":"butt","linejoin":"round"},"v":1},"parts":1,"v":1}</sld:VendorOption>
          </sld:PolygonSymbolizer>
        </sld:Rule>
      </sld:FeatureTypeStyle>
    </sld:UserStyle>
  </sld:NamedLayer>
</sld:StyledLayerDescriptor>
