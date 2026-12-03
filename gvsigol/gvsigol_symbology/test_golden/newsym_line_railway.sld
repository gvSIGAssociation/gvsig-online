<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="1.0.0">
  <sld:NamedLayer>
    <sld:Name>test_layer</sld:Name>
    <sld:UserStyle>
      <sld:Name>newsym_line_railway</sld:Name>
      <sld:Title>newsym_line_railway title</sld:Title>
      <sld:FeatureTypeStyle>
        <sld:Rule>
          <sld:Name>newsym_r</sld:Name>
          <sld:Title>newsym_r</sld:Title>
          <sld:LineSymbolizer>
            <sld:Stroke>
              <sld:CssParameter name="stroke">#333333</sld:CssParameter>
              <sld:CssParameter name="stroke-width">2</sld:CssParameter>
              <sld:CssParameter name="stroke-opacity">1.0</sld:CssParameter>
            </sld:Stroke>
            <sld:VendorOption name="gvsigol-symbol">{"columns":{"stroke":"#333333","stroke_dash_array":"none","stroke_opacity":1.0,"stroke_width":2},"kind":"line","options":{"end":null,"line":true,"marks":{"fill":null,"shape":"shape://vertline","size":10,"spacing":12,"start":0,"stroke":"#333333","stroke_width":2},"start":null,"stroke":{"dash_offset":0,"linecap":"butt","linejoin":"miter","offset":0},"v":1},"parts":2,"v":1}</sld:VendorOption>
          </sld:LineSymbolizer>
          <sld:LineSymbolizer>
            <sld:Stroke>
              <sld:GraphicStroke>
                <sld:Graphic>
                  <sld:Mark>
                    <sld:WellKnownName>shape://vertline</sld:WellKnownName>
                    <sld:Stroke>
                      <sld:CssParameter name="stroke">#333333</sld:CssParameter>
                      <sld:CssParameter name="stroke-width">2</sld:CssParameter>
                    </sld:Stroke>
                  </sld:Mark>
                  <sld:Size>10</sld:Size>
                </sld:Graphic>
              </sld:GraphicStroke>
              <sld:CssParameter name="stroke-dasharray">10 12</sld:CssParameter>
            </sld:Stroke>
          </sld:LineSymbolizer>
        </sld:Rule>
      </sld:FeatureTypeStyle>
    </sld:UserStyle>
  </sld:NamedLayer>
</sld:StyledLayerDescriptor>
