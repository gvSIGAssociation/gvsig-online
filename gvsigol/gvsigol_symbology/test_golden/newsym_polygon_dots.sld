<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="1.0.0">
  <sld:NamedLayer>
    <sld:Name>test_layer</sld:Name>
    <sld:UserStyle>
      <sld:Name>newsym_polygon_dots</sld:Name>
      <sld:Title>newsym_polygon_dots title</sld:Title>
      <sld:FeatureTypeStyle>
        <sld:Rule>
          <sld:Name>newsym_r</sld:Name>
          <sld:Title>newsym_r</sld:Title>
          <sld:PolygonSymbolizer>
            <sld:Fill>
              <sld:CssParameter name="fill">#ffffcc</sld:CssParameter>
              <sld:CssParameter name="fill-opacity">1.0</sld:CssParameter>
            </sld:Fill>
            <sld:VendorOption name="gvsigol-symbol">{"columns":{"fill":"#ffffcc","fill_opacity":1.0,"stroke":"#222222","stroke_dash_array":"none","stroke_opacity":1.0,"stroke_width":1},"kind":"polygon","options":{"fill":{"hatch":{"background":true,"color":"#000000","pattern":"dots","spacing":12,"width":2},"type":"hatch"},"stroke":{"dash_offset":0,"linecap":"butt","linejoin":"miter"},"v":1},"parts":2,"v":1}</sld:VendorOption>
          </sld:PolygonSymbolizer>
          <sld:PolygonSymbolizer>
            <sld:Fill>
              <sld:GraphicFill>
                <sld:Graphic>
                  <sld:Mark>
                    <sld:WellKnownName>circle</sld:WellKnownName>
                    <sld:Fill>
                      <sld:CssParameter name="fill">#000000</sld:CssParameter>
                    </sld:Fill>
                  </sld:Mark>
                  <sld:Size>4</sld:Size>
                </sld:Graphic>
              </sld:GraphicFill>
            </sld:Fill>
            <sld:Stroke>
              <sld:CssParameter name="stroke">#222222</sld:CssParameter>
              <sld:CssParameter name="stroke-width">1</sld:CssParameter>
              <sld:CssParameter name="stroke-opacity">1.0</sld:CssParameter>
            </sld:Stroke>
            <sld:VendorOption name="graphic-margin">4</sld:VendorOption>
          </sld:PolygonSymbolizer>
        </sld:Rule>
      </sld:FeatureTypeStyle>
    </sld:UserStyle>
  </sld:NamedLayer>
</sld:StyledLayerDescriptor>
