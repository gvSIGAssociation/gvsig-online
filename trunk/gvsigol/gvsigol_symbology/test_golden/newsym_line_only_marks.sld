<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="1.0.0">
  <sld:NamedLayer>
    <sld:Name>test_layer</sld:Name>
    <sld:UserStyle>
      <sld:Name>newsym_line_only_marks</sld:Name>
      <sld:Title>newsym_line_only_marks title</sld:Title>
      <sld:FeatureTypeStyle>
        <sld:Rule>
          <sld:Name>newsym_r</sld:Name>
          <sld:Title>newsym_r</sld:Title>
          <sld:LineSymbolizer>
            <sld:Stroke>
              <sld:GraphicStroke>
                <sld:Graphic>
                  <sld:Mark>
                    <sld:WellKnownName>circle</sld:WellKnownName>
                    <sld:Fill>
                      <sld:CssParameter name="fill">#cc3333</sld:CssParameter>
                    </sld:Fill>
                  </sld:Mark>
                  <sld:Size>6</sld:Size>
                </sld:Graphic>
              </sld:GraphicStroke>
              <sld:CssParameter name="stroke-dasharray">6 10</sld:CssParameter>
            </sld:Stroke>
            <sld:VendorOption name="gvsigol-symbol">{"columns":{"stroke":"#333333","stroke_dash_array":"none","stroke_opacity":1.0,"stroke_width":2},"kind":"line","options":{"end":null,"line":false,"marks":{"fill":"#cc3333","shape":"circle","size":6,"spacing":10,"start":0,"stroke":"#000000","stroke_width":0},"start":null,"stroke":{"dash_offset":0,"linecap":"butt","linejoin":"miter","offset":0},"v":1},"parts":1,"v":1}</sld:VendorOption>
          </sld:LineSymbolizer>
        </sld:Rule>
      </sld:FeatureTypeStyle>
    </sld:UserStyle>
  </sld:NamedLayer>
</sld:StyledLayerDescriptor>
