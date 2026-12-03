<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="1.0.0">
  <sld:NamedLayer>
    <sld:Name>test_layer</sld:Name>
    <sld:UserStyle>
      <sld:Name>ct</sld:Name>
      <sld:Title>ct title</sld:Title>
      <sld:FeatureTypeStyle>
        <sld:Rule>
          <sld:Name>ct_rule</sld:Name>
          <sld:Title>ct_rule</sld:Title>
          <sld:RasterSymbolizer>
            <sld:ColorMap type="intervals">
              <sld:ColorMapEntry color="#000000" quantity="0.0" label="e0" opacity="1.0"/>
              <sld:ColorMapEntry color="#888888" quantity="50.5" label="e1" opacity="1.0"/>
              <sld:ColorMapEntry color="#ffffff" quantity="100.0" label="e2" opacity="1.0"/>
            </sld:ColorMap>
            <sld:ColorMapEntry/>
          </sld:RasterSymbolizer>
        </sld:Rule>
      </sld:FeatureTypeStyle>
    </sld:UserStyle>
  </sld:NamedLayer>
</sld:StyledLayerDescriptor>
